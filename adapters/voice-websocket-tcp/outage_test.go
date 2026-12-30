package main

import (
	"context"
	"testing"
	"time"
)

func TestTheFirstToSettleDecides(t *testing.T) {
	for _, first := range []string{replied, abandoned} {
		o := options{epoch: outageEpoch, control: t.TempDir()}
		if won, err := o.settle(first); err != nil || !won {
			t.Fatalf("%s: %v %v", first, won, err)
		}
		for _, late := range []string{replied, abandoned} {
			if won, err := o.settle(late); err != nil || won {
				t.Fatalf("%s after %s: %v %v", late, first, won, err)
			}
		}
		if gone := o.awaitAbandoned(t.Context()); gone != (first == abandoned) {
			t.Fatalf("%s: abandoned %v", first, gone)
		}
	}
}

func TestNobodyGivesUpBeforeEpoch4(t *testing.T) {
	o := options{epoch: outageEpoch - 1, control: t.TempDir()}
	for range 2 {
		if won, err := o.settle(replied); err != nil || !won {
			t.Fatal(won, err)
		}
	}
	if won, err := o.settle(abandoned); err != nil || won {
		t.Fatal(won, err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Millisecond)
	defer cancel()
	if o.awaitAbandoned(ctx) {
		t.Fatal("abandoned")
	}
}

func TestSettleFailsLoud(t *testing.T) {
	o := options{epoch: outageEpoch, control: t.TempDir() + "/missing"}
	if won, err := o.settle(abandoned); err == nil || won {
		t.Fatal(won, err)
	}
}
