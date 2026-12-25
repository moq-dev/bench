use std::{
    collections::VecDeque,
    time::{Duration, Instant},
};

const WINDOW: Duration = Duration::from_secs(1);
/// SRTP appends a 10-byte authentication tag (HMAC-SHA1-80) to each RTP packet.
const SRTP_TAG: usize = 10;

/// The RTP payloads sent in the last second. str0m leaves dividing its estimate to the
/// application, and real NACK retransmissions have to fit in it too.
#[derive(Default)]
pub struct Sent {
    packets: VecDeque<(Instant, usize, bool)>,
    nacks: u64,
    last_nack: Option<Instant>,
}

impl Sent {
    /// Record observed cumulative NACKs from str0m egress stats so bandwidth-probe
    /// spurious RTX packets are not charged against video bitrate when no NACKs arrived.
    pub fn observe_nacks(&mut self, now: Instant, nacks: u64) {
        if nacks > self.nacks {
            self.nacks = nacks;
            self.last_nack = Some(now);
        }
    }

    /// Record one datagram. `resend` tells whether a payload type carries RTX.
    /// Blank padding/probe packets carry the RTP padding bit (`0x20`) and are excluded;
    /// RTX packets are classified dynamically in `left` once NACKs are observed.
    pub fn add(&mut self, now: Instant, datagram: &[u8], resend: impl Fn(u8) -> bool) {
        if let Some((pt, payload, padded)) = rtp(datagram) {
            if padded {
                return;
            }
            self.packets.push_back((now, payload, resend(pt)));
            self.expire(now);
        }
    }

    /// Take the resent share off an estimate, up to half, as libwebrtc does:
    /// https://webrtc.googlesource.com/src/+/refs/heads/main/modules/video_coding/fec_controller_default.cc
    pub fn left(&mut self, estimate: i32, now: Instant) -> i32 {
        self.expire(now);
        let recent_nack = self
            .last_nack
            .is_some_and(|at| now.saturating_duration_since(at) <= Duration::from_millis(1500));
        let total: usize = self.packets.iter().map(|p| p.1).sum();
        let resent: usize = if recent_nack {
            self.packets.iter().filter(|p| p.2).map(|p| p.1).sum()
        } else {
            0
        };
        let share = (resent as f64 / total.max(1) as f64).min(0.5);
        (f64::from(estimate) * (1. - share)) as i32
    }

    fn expire(&mut self, now: Instant) {
        while (self.packets.front()).is_some_and(|p| now.saturating_duration_since(p.0) > WINDOW) {
            self.packets.pop_front();
        }
    }
}

/// The payload type, payload size (excluding SRTP auth tag), and padding bit of an RTP packet,
/// told from the STUN, DTLS and RTCP on the same port as RFC 7983 and RFC 5761 do.
fn rtp(datagram: &[u8]) -> Option<(u8, usize, bool)> {
    let (first, pt) = (*datagram.first()?, *datagram.get(1)? & 0x7f);
    if !(128..192).contains(&first) || (64..96).contains(&pt) {
        return None;
    }
    let padded = (first & 0x20) != 0;
    let mut header = 12 + 4 * usize::from(first & 0x0f);
    if first & 0x10 != 0 {
        let words = datagram.get(header + 2..header + 4)?;
        header += 4 + 4 * usize::from(u16::from_be_bytes([words[0], words[1]]));
    }
    Some((pt, datagram.len().checked_sub(header + SRTP_TAG)?, padded))
}

#[cfg(test)]
mod tests {
    use super::*;

    const VIDEO: u8 = 127;
    const RTX: u8 = 121;

    fn packet(pt: u8, payload: usize) -> Vec<u8> {
        // One extension word follows the fixed header, plus 10-byte SRTP auth tag.
        let mut packet = vec![0; 20 + payload + SRTP_TAG];
        (packet[0], packet[1], packet[15]) = (0x90, 0x80 | pt, 1);
        packet
    }

    fn padded_packet(pt: u8, payload: usize) -> Vec<u8> {
        let mut packet = packet(pt, payload);
        packet[0] |= 0x20;
        packet
    }

    #[test]
    fn resends_share_the_estimate() {
        let start = Instant::now();
        let at = |ms| start + Duration::from_millis(ms);
        let left = |first: (u8, usize), second: (u8, usize), now, nacks| {
            let mut sent = Sent::default();
            sent.observe_nacks(start, nacks);
            for (ms, (pt, payload)) in [(0, first), (500, second)] {
                sent.add(at(ms), &packet(pt, payload), |pt| pt == RTX);
            }
            sent.left(1000, at(now))
        };
        assert_eq!(Sent::default().left(1000, start), 1000);
        assert_eq!(left((VIDEO, 750), (VIDEO, 250), 1000, 1), 1000);
        assert_eq!(left((VIDEO, 750), (RTX, 250), 1000, 1), 750);
        assert_eq!(left((VIDEO, 100), (RTX, 900), 1000, 1), 500);
        assert_eq!(left((RTX, 900), (VIDEO, 100), 1001, 1), 1000);
        // Without NACKs, RTX packets are bandwidth probes and must not cut video bitrate.
        assert_eq!(left((VIDEO, 100), (RTX, 900), 1000, 0), 1000);
        // Padded probe packets never count as resends even after a NACK.
        let mut sent = Sent::default();
        sent.observe_nacks(start, 1);
        sent.add(start, &packet(VIDEO, 500), |pt| pt == RTX);
        sent.add(start, &padded_packet(RTX, 500), |pt| pt == RTX);
        assert_eq!(sent.left(1000, start), 1000);
        // RTX sent before the stats callback reports a NACK is deducted once NACKs arrive.
        let mut delayed = Sent::default();
        delayed.add(at(0), &packet(VIDEO, 750), |pt| pt == RTX);
        delayed.add(at(50), &packet(RTX, 250), |pt| pt == RTX);
        assert_eq!(delayed.left(1000, at(60)), 1000);
        delayed.observe_nacks(at(100), 1);
        assert_eq!(delayed.left(1000, at(100)), 750);
    }

    #[test]
    fn only_rtp_counts() {
        assert_eq!(rtp(&packet(VIDEO, 300)), Some((VIDEO, 300, false)));
        assert_eq!(rtp(&padded_packet(RTX, 300)), Some((RTX, 300, true)));
        assert_eq!(rtp(&[0x80, 200, 0, 1, 0, 0, 0, 0]), None); // RTCP sender report
        assert_eq!(rtp(&[0, 1, 0, 0]), None); // STUN
        assert_eq!(rtp(&[22, 254, 253]), None); // DTLS
        assert_eq!(rtp(&[]), None);
    }
}
