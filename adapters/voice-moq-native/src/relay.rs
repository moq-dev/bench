//! The shipped `moq-relay` at its defaults, open to anonymous sessions.

use std::net::SocketAddr;
use std::path::PathBuf;
use std::process::Stdio;

use anyhow::Context;
use serde_json::Value;
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, Command};

fn native_binary() -> anyhow::Result<(PathBuf, String)> {
    let root = std::env::var_os("BENCH_MOQ_NATIVE")
        .context("BENCH_MOQ_NATIVE is required for moq-relay")?;
    let root = PathBuf::from(root);
    let revision = std::fs::read_to_string(root.join("revision"))?
        .trim()
        .to_owned();
    anyhow::ensure!(
        revision.len() == 40 && revision.bytes().all(|byte| byte.is_ascii_hexdigit()),
        "invalid moq-relay revision"
    );
    Ok((root.join("bin/moq-relay"), revision))
}

pub struct Relay {
    pub addr: SocketAddr,
    pub version: String,
    internal: SocketAddr,
    /// Killed when this drops.
    pub child: Child,
}

impl Relay {
    pub async fn spawn(bind: SocketAddr) -> anyhow::Result<Self> {
        let (binary, version) = native_binary()?;
        let mut child = Command::new(binary)
            .args([
                "--listen",
                &bind.to_string(),
                "--listen-tls-generate",
                "localhost",
            ])
            .args([
                "--auth-public",
                "",
                "--internal-listen",
                "127.0.0.1:0",
                "--log-level",
                "info",
            ])
            .env("NO_COLOR", "1")
            .env_remove("RUST_LOG")
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true)
            .spawn()?;
        let (stdout, stderr) = (child.stdout.take().unwrap(), child.stderr.take().unwrap());
        let (lines, mut logged) = tokio::sync::mpsc::unbounded_channel();
        tokio::spawn(forward(stdout, lines.clone()));
        tokio::spawn(forward(stderr, lines));
        let (mut quic, mut internal) = (None, None);
        while quic.is_none() || internal.is_none() {
            let line = logged
                .recv()
                .await
                .context("moq-relay exited before listening")?;
            match listening(&line) {
                Some(("quic", addr)) => quic = Some(addr),
                Some(("internal", addr)) => internal = Some(addr),
                _ => {}
            }
        }
        Ok(Self {
            addr: quic.unwrap(),
            internal: internal.unwrap(),
            version,
            child,
        })
    }

    /// Every live session, as the relay reports it.
    pub async fn sessions(&self) -> anyhow::Result<Vec<Value>> {
        let mut stream = tokio::net::TcpStream::connect(self.internal).await?;
        let request = format!("GET /sessions HTTP/1.0\r\nHost: {}\r\n\r\n", self.internal);
        stream.write_all(request.as_bytes()).await?;
        let mut response = String::new();
        stream.read_to_string(&mut response).await?;
        let (head, body) = response
            .split_once("\r\n\r\n")
            .context("truncated relay response")?;
        let status = head.lines().next().unwrap_or_default();
        anyhow::ensure!(status.contains(" 200 "), "relay answered {status}");
        let mut list: Value = serde_json::from_str(body)?;
        match list["sessions"].take() {
            Value::Array(sessions) => Ok(sessions),
            _ => anyhow::bail!("relay listed no sessions"),
        }
    }
}

/// Pass the relay's log through to ours, keeping its pipe drained.
async fn forward(
    from: impl tokio::io::AsyncRead + Unpin,
    lines: tokio::sync::mpsc::UnboundedSender<String>,
) {
    let mut from = BufReader::new(from).lines();
    while let Ok(Some(line)) = from.next_line().await {
        eprintln!("{line}");
        let _ = lines.send(line);
    }
}

/// The `(kind, addr)` of a relay's `listening` line.
fn listening(line: &str) -> Option<(&str, SocketAddr)> {
    let fields = line.split_once(" listening ")?.1;
    let field = |name| {
        fields
            .split_whitespace()
            .find_map(|field| field.strip_prefix(name))
    };
    Some((
        field("kind=")?.trim_matches('"'),
        field("addr=")?.parse().ok()?,
    ))
}

#[cfg(test)]
mod tests {
    #[test]
    fn listening_lines_name_the_socket() {
        let line = r#"2026-12-23T17:32:23Z  INFO moq_relay::relay: listening addr=10.231.0.2:40800 kind="quic""#;
        assert_eq!(
            super::listening(line),
            Some(("quic", "10.231.0.2:40800".parse().unwrap()))
        );
        assert_eq!(
            super::listening("INFO moq_relay::cluster: cluster initialized hop_id=1"),
            None
        );
    }
}
