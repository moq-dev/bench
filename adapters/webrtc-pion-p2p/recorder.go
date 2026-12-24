package main

import (
	"bytes"
	"errors"
	"os"
	"sync"
)

// recorder writes the harness's copy of what played on its own goroutine. Pion times a packet's
// arrival when the application reads it, so a write that stalled the receiver would look like a
// congested link to GCC, and like late pictures to the grader. The queue holds at most the clip.
type recorder struct {
	file   *os.File
	mu     sync.Mutex
	change *sync.Cond
	queue  [][]byte
	closed bool
	done   chan struct{}
	err    error
}

func newRecorder(file *os.File) *recorder {
	w := &recorder{file: file, done: make(chan struct{})}
	w.change = sync.NewCond(&w.mu)
	go w.run()
	return w
}

func (w *recorder) run() {
	defer close(w.done)
	for {
		w.mu.Lock()
		for len(w.queue) == 0 && !w.closed {
			w.change.Wait()
		}
		queue := w.queue
		w.queue = nil
		w.mu.Unlock()
		if queue == nil {
			return
		}
		for i, data := range queue {
			if w.err == nil {
				_, w.err = w.file.Write(data)
			}
			queue[i] = nil
		}
	}
}

// write queues a copy of data and never waits for the disk. drain reports a failure.
func (w *recorder) write(data []byte) {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.queue = append(w.queue, bytes.Clone(data))
	w.change.Signal()
}

// drain waits until everything queued is written. Nothing may be queued after it.
func (w *recorder) drain() error {
	w.mu.Lock()
	w.closed = true
	w.change.Signal()
	w.mu.Unlock()
	<-w.done
	return w.err
}

func (w *recorder) close() error {
	return errors.Join(w.drain(), w.file.Close())
}
