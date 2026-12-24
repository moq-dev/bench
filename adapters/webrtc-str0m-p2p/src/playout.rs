use std::collections::BTreeMap;

// str0m ships no player, so the adapter supplies the smallest one an application would, the
// same in the Pion row. ../../native-playout.json holds the cases both test. The numbers are
// LiveKit SIP's, a deployed Pion application: start and refill at 3 frames of 20 ms, hold at
// most 5 and drop the oldest past that.
// https://github.com/livekit/media-sdk/blob/f4ff9a46ad4010886cec8ff3a0e347169095fbd6/mixer/mixer.go
pub const FRAME_MS: f64 = 20.;
pub const START_FRAMES: i64 = 3;
pub const MOST_FRAMES: i64 = 5;

/// Decides when each Opus packet plays. A slot is one frame of source time.
#[derive(Default)]
pub struct Playout {
    queue: BTreeMap<i64, Vec<u8>>,
    /// The next to play.
    slot: i64,
    /// When slot 0 plays, or would have. None while nothing is queued to play.
    origin: Option<f64>,
    started: bool,
    /// Nothing played right before the next slot.
    gap: bool,
    pub dropped: usize,
    pub late: usize,
    pub refills: usize,
}

pub struct Heard {
    pub data: Vec<u8>,
    pub at: f64,
    /// Whether the device was silent before it.
    pub fresh: bool,
}

impl Playout {
    /// The next packet due by now. Call it until it returns none before each push.
    pub fn pop(&mut self, now: f64) -> Option<Heard> {
        while let Some(at) = self.next().filter(|at| *at <= now) {
            if self.queue.is_empty() {
                self.origin = None;
                break;
            }
            let data = self.queue.remove(&self.slot);
            self.slot += 1;
            let fresh = std::mem::replace(&mut self.gap, data.is_none());
            if let Some(data) = data {
                return Some(Heard { data, at, fresh });
            }
        }
        None
    }

    /// Queue a packet and return those it drops, oldest first.
    pub fn push(&mut self, slot: i64, data: Vec<u8>, now: f64) -> Vec<Vec<u8>> {
        if self.started && slot < self.slot || self.queue.contains_key(&slot) {
            self.late += 1;
            return vec![];
        }
        let mut origin = self.origin.unwrap_or_else(|| {
            self.refills += usize::from(self.started);
            (self.slot, self.started, self.gap) = (slot, true, true);
            now + FRAME_MS * (START_FRAMES - slot) as f64
        });
        self.queue.insert(slot, data);
        let mut dropped = vec![];
        while slot - self.slot >= MOST_FRAMES {
            dropped.extend(self.queue.remove(&self.slot));
            self.slot += 1;
            // What is left plays that much sooner, right after what is playing now.
            origin -= FRAME_MS;
        }
        self.origin = Some(origin);
        self.dropped += dropped.len();
        dropped
    }

    /// When the next slot plays.
    pub fn next(&self) -> Option<f64> {
        self.origin
            .map(|origin| origin + FRAME_MS * self.slot as f64)
    }

    /// When slot 0 plays, or would have, which places pictures too.
    pub fn origin(&self) -> Option<f64> {
        self.origin
    }
}

#[test]
fn shared_playout() {
    let file: serde_json::Value =
        serde_json::from_str(include_str!("../../native-playout.json")).unwrap();
    let cases = file["cases"].as_array().unwrap();
    assert!(!cases.is_empty());
    for case in cases {
        let mut playout = Playout::default();
        let mut played = vec![];
        for now in 0..1000 {
            while let Some(h) = playout.pop(f64::from(now)) {
                played.push(serde_json::json!([h.data[0], h.at as i64, h.fresh]));
            }
            for arrive in case["arrive"].as_array().unwrap() {
                if arrive[0] == now {
                    let slot = arrive[1].as_i64().unwrap();
                    playout.push(slot, vec![slot as u8], f64::from(now));
                }
            }
            for picture in case["pictures"].as_array().unwrap() {
                if picture[0] == now {
                    let due = playout
                        .origin()
                        .map(|origin| origin + picture[1].as_f64().unwrap());
                    assert_eq!(due, picture[2].as_f64(), "{} at {now} ms", case["name"]);
                }
            }
        }
        assert_eq!(serde_json::json!(played), case["play"], "{}", case["name"]);
        let counts = [playout.dropped, playout.late, playout.refills];
        let want = ["dropped", "late", "refills"].map(|key| case[key].as_u64().unwrap() as usize);
        assert_eq!(counts, want, "{}", case["name"]);
    }
}
