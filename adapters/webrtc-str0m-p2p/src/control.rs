use anyhow::Result;
use std::{
    fs, io,
    path::{Path, PathBuf},
    thread,
    time::{Duration, Instant},
};

/// Files shared with the other role, out of band.
pub struct Control(pub PathBuf);

impl Control {
    pub fn write(&self, name: &str, body: &str) -> Result<()> {
        // The other role must never observe a partial file.
        let partial = self.0.join(format!("{name}.tmp"));
        fs::write(&partial, body)?;
        Ok(fs::rename(partial, self.0.join(name))?)
    }
    pub fn read(&self, name: &str) -> Result<Option<String>> {
        match fs::read_to_string(self.0.join(Path::new(name))) {
            Ok(body) => Ok(Some(body)),
            Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
            Err(e) => Err(e.into()),
        }
    }
    /// Block until the other role writes the file. The runner bounds it.
    pub fn wait(&self, name: &str) -> Result<String> {
        loop {
            if let Some(body) = self.read(name)? {
                return Ok(body);
            }
            thread::sleep(POLL);
        }
    }
}

pub const POLL: Duration = Duration::from_millis(5);

/// One instant on the host's CLOCK_MONOTONIC, which both roles and the runner
/// share. `Instant` hides its reading.
#[derive(Clone, Copy)]
pub struct Clock {
    pub at: Instant,
    pub ms: f64,
}

impl Clock {
    pub fn now() -> Result<Self> {
        let mut ts = libc::timespec {
            tv_sec: 0,
            tv_nsec: 0,
        };
        let at = Instant::now();
        // SAFETY: `ts` is a valid timespec for the call to fill.
        if unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) } != 0 {
            return Err(io::Error::last_os_error().into());
        }
        let ms = ts.tv_sec as f64 * 1e3 + ts.tv_nsec as f64 / 1e6;
        Ok(Self { at, ms })
    }
    pub fn elapsed(&self) -> f64 {
        self.ms + self.at.elapsed().as_secs_f64() * 1000.
    }
}
