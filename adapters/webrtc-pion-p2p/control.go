package main

import (
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"time"

	"golang.org/x/sys/unix"
)

// control exchanges out-of-band JSON files with the other role.
type control string

func (c control) write(name string, v any) error {
	path := filepath.Join(string(c), name)
	if err := writeJSON(path+".tmp", v); err != nil {
		return err
	}
	// The other role must never observe a partial file.
	return os.Rename(path+".tmp", path)
}

// wait blocks until the other role writes the file. The runner bounds it.
func (c control) wait(name string, v any) error {
	for {
		b, err := os.ReadFile(filepath.Join(string(c), name))
		if err == nil {
			return json.Unmarshal(b, v)
		}
		if !errors.Is(err, fs.ErrNotExist) {
			return err
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func writeJSON(path string, v any) error {
	b, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(path, append(b, '\n'), 0644)
}

// clock pins one instant to the host's CLOCK_MONOTONIC, which both roles and
// the runner share. Go hides the monotonic reading of its own times.
type clock struct {
	at    time.Time
	start float64
}

func newClock() (clock, error) {
	var ts unix.Timespec
	at := time.Now()
	err := unix.ClockGettime(unix.CLOCK_MONOTONIC, &ts)
	return clock{at, float64(ts.Nano()) / 1e6}, err
}

func (c clock) ms(t time.Time) float64 {
	return c.start + float64(t.Sub(c.at))/float64(time.Millisecond)
}
