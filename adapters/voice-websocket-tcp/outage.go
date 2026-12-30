package main

import (
	"context"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"time"
)

// From this epoch on the WebSocket library has to survive an address change by itself. It never
// reconnects, so the call is graded as an outage instead of one that this adapter repaired.
const outageEpoch = 4

// errOutage ends a call whose turn never reached the agent.
var errOutage = errors.New("the turn never reached the agent")

const (
	replied   = "reply"
	abandoned = "abort"
)

// settle decides how the turn ends: the agent answers it, or the caller gives up. The first of the
// two to ask wins, so a late answer can never cross a hang-up.
func (o options) settle(outcome string) (bool, error) {
	if o.epoch < outageEpoch {
		return outcome == replied, nil
	}
	err := os.Symlink(outcome, filepath.Join(o.control, "turn"))
	if errors.Is(err, fs.ErrExist) {
		return false, nil
	}
	return err == nil, err
}

// awaitAbandoned returns once the caller has given up, or ctx ends.
func (o options) awaitAbandoned(ctx context.Context) bool {
	for ctx.Err() == nil {
		if outcome, _ := os.Readlink(filepath.Join(o.control, "turn")); outcome != "" {
			return outcome == abandoned
		}
		time.Sleep(10 * time.Millisecond)
	}
	return false
}
