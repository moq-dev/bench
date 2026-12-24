package main

import "time"

// Pion ships no player, so the adapter supplies the smallest one an application would, the
// same in the str0m row. ../native-playout.json holds the cases both test. The numbers are
// LiveKit SIP's, a deployed Pion application: start and refill at 3 frames of 20 ms, hold at
// most 5 and drop the oldest past that.
// https://github.com/livekit/media-sdk/blob/f4ff9a46ad4010886cec8ff3a0e347169095fbd6/mixer/mixer.go
const (
	startFrames = 3
	mostFrames  = 5
)

// playout decides when each Opus packet plays. A slot is one frame of source time.
type playout struct {
	queue map[int64][]byte
	slot  int64 // The next to play.
	// When slot 0 plays, or would have. Zero while nothing is queued to play.
	origin  time.Time
	started bool
	gap     bool // Nothing played right before the next slot.

	dropped, late, refills int
}

type heard struct {
	data []byte
	at   time.Time
	// Whether the device was silent before it.
	fresh bool
}

// pop returns the next packet due by now. Call it until it returns nil before each push.
func (p *playout) pop(now time.Time) *heard {
	for !p.origin.IsZero() && !p.next().After(now) {
		if len(p.queue) == 0 {
			p.origin = time.Time{}
			break
		}
		at, data := p.next(), p.queue[p.slot]
		delete(p.queue, p.slot)
		p.slot++
		if data != nil {
			h := &heard{data, at, p.gap}
			p.gap = false
			return h
		}
		p.gap = true
	}
	return nil
}

// push queues a packet and returns those it drops, oldest first.
func (p *playout) push(slot int64, data []byte, now time.Time) (dropped [][]byte) {
	if p.started && slot < p.slot || p.queue[slot] != nil {
		p.late++
		return nil
	}
	if p.origin.IsZero() {
		if p.started {
			p.refills++
		}
		p.slot, p.started, p.gap = slot, true, true
		p.origin = now.Add(audioPeriod * time.Duration(startFrames-slot))
		p.queue = map[int64][]byte{}
	}
	p.queue[slot] = data
	for ; slot-p.slot >= mostFrames; p.slot++ {
		if old := p.queue[p.slot]; old != nil {
			dropped = append(dropped, old)
			delete(p.queue, p.slot)
		}
		// What is left plays that much sooner, right after what is playing now.
		p.origin = p.origin.Add(-audioPeriod)
	}
	p.dropped += len(dropped)
	return dropped
}

// next is when the next slot plays, or zero.
func (p *playout) next() time.Time { return p.due(audioPeriod * time.Duration(p.slot)) }

// due is when media of a source time plays, or zero when no audio is there to follow.
func (p *playout) due(source time.Duration) time.Time {
	if p.origin.IsZero() {
		return p.origin
	}
	return p.origin.Add(source)
}
