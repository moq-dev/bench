use std::{
    collections::VecDeque,
    time::{Duration, Instant},
};

const WINDOW: Duration = Duration::from_secs(1);

/// The RTP payloads sent in the last second. str0m leaves dividing its estimate to the
/// application, and resent packets have to fit in it too. Unlike Pion's, it leaves out headers.
#[derive(Default)]
pub struct Sent(VecDeque<(Instant, usize, bool)>);

impl Sent {
    /// Record one datagram. `resend` tells whether a payload type carries RTX. str0m sends its
    /// padding and probes that way too, so those count as resent.
    pub fn add(&mut self, now: Instant, datagram: &[u8], resend: impl Fn(u8) -> bool) {
        if let Some((pt, payload)) = rtp(datagram) {
            self.0.push_back((now, payload, resend(pt)));
            self.expire(now);
        }
    }

    /// Take the resent share off an estimate, up to half, as libwebrtc does:
    /// https://webrtc.googlesource.com/src/+/refs/heads/main/modules/video_coding/fec_controller_default.cc
    pub fn left(&mut self, estimate: i32, now: Instant) -> i32 {
        self.expire(now);
        let total: usize = self.0.iter().map(|p| p.1).sum();
        let resent: usize = self.0.iter().filter(|p| p.2).map(|p| p.1).sum();
        let share = (resent as f64 / total.max(1) as f64).min(0.5);
        (f64::from(estimate) * (1. - share)) as i32
    }

    fn expire(&mut self, now: Instant) {
        while (self.0.front()).is_some_and(|p| now.saturating_duration_since(p.0) > WINDOW) {
            self.0.pop_front();
        }
    }
}

/// The payload type and payload size of an RTP packet, told from the STUN, DTLS and RTCP on
/// the same port as RFC 7983 and RFC 5761 do. SRTP leaves the header readable.
fn rtp(datagram: &[u8]) -> Option<(u8, usize)> {
    let (first, pt) = (*datagram.first()?, *datagram.get(1)? & 0x7f);
    if !(128..192).contains(&first) || (64..96).contains(&pt) {
        return None;
    }
    let mut header = 12 + 4 * usize::from(first & 0x0f);
    if first & 0x10 != 0 {
        let words = datagram.get(header + 2..header + 4)?;
        header += 4 + 4 * usize::from(u16::from_be_bytes([words[0], words[1]]));
    }
    Some((pt, datagram.len().checked_sub(header)?))
}

#[cfg(test)]
mod tests {
    use super::*;

    const VIDEO: u8 = 127;
    const RTX: u8 = 121;

    fn packet(pt: u8, payload: usize) -> Vec<u8> {
        // One extension word follows the fixed header.
        let mut packet = vec![0; 20 + payload];
        (packet[0], packet[1], packet[15]) = (0x90, 0x80 | pt, 1);
        packet
    }

    #[test]
    fn resends_share_the_estimate() {
        let start = Instant::now();
        let at = |ms| start + Duration::from_millis(ms);
        let left = |first: (u8, usize), second: (u8, usize), now| {
            let mut sent = Sent::default();
            for (ms, (pt, payload)) in [(0, first), (500, second)] {
                sent.add(at(ms), &packet(pt, payload), |pt| pt == RTX);
            }
            sent.left(1000, at(now))
        };
        assert_eq!(Sent::default().left(1000, start), 1000);
        assert_eq!(left((VIDEO, 750), (VIDEO, 250), 1000), 1000);
        assert_eq!(left((VIDEO, 750), (RTX, 250), 1000), 750);
        assert_eq!(left((VIDEO, 100), (RTX, 900), 1000), 500);
        assert_eq!(left((RTX, 900), (VIDEO, 100), 1001), 1000);
    }

    #[test]
    fn only_rtp_counts() {
        assert_eq!(rtp(&packet(VIDEO, 300)), Some((VIDEO, 300)));
        assert_eq!(rtp(&[0x80, 200, 0, 1, 0, 0, 0, 0]), None); // RTCP sender report
        assert_eq!(rtp(&[0, 1, 0, 0]), None); // STUN
        assert_eq!(rtp(&[22, 254, 253]), None); // DTLS
        assert_eq!(rtp(&[]), None);
    }
}
