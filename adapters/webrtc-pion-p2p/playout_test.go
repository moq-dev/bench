package main

import (
	"encoding/json"
	"os"
	"reflect"
	"testing"
	"time"
)

func TestSharedPlayout(t *testing.T) {
	raw, err := os.ReadFile("../native-playout.json")
	if err != nil {
		t.Fatal(err)
	}
	var file struct {
		Cases []struct {
			Name                   string
			Arrive                 [][2]int64
			Play                   [][3]any
			Pictures               [][3]*float64
			Dropped, Late, Refills int
		}
	}
	if err := json.Unmarshal(raw, &file); err != nil || len(file.Cases) == 0 {
		t.Fatalf("%d cases: %v", len(file.Cases), err)
	}
	start := time.Unix(100, 0)
	ms := func(at time.Time) float64 { return float64(at.Sub(start)) / 1e6 }
	for _, c := range file.Cases {
		t.Run(c.Name, func(t *testing.T) {
			var p playout
			var played [][3]any
			for now := range int64(1000) {
				at := start.Add(time.Duration(now) * time.Millisecond)
				for h := p.pop(at); h != nil; h = p.pop(at) {
					played = append(played, [3]any{float64(h.data[0]), ms(h.at), h.fresh})
				}
				for _, a := range c.Arrive {
					if a[0] == now {
						p.push(a[1], []byte{byte(a[1])}, at)
					}
				}
				for _, q := range c.Pictures {
					if *q[0] != float64(now) {
						continue
					}
					due := p.due(time.Duration(*q[1] * 1e6))
					if due.IsZero() != (q[2] == nil) || q[2] != nil && ms(due) != *q[2] {
						t.Errorf("picture asked at %d ms is due at %v", now, due)
					}
				}
			}
			if !reflect.DeepEqual(played, c.Play) {
				t.Errorf("played %v, want %v", played, c.Play)
			}
			if p.dropped != c.Dropped || p.late != c.Late || p.refills != c.Refills {
				t.Errorf("dropped %d, late %d, refills %d", p.dropped, p.late, p.refills)
			}
		})
	}
}
