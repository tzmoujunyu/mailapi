package milvlgbridge

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"strings"
	"testing"
)

func TestMeteringBridgeProofAndRevision(t *testing.T) {
	tokenHash = ""
	secret := strings.Repeat("fixture", 8)
	sum := sha256.Sum256([]byte(secret))
	digest := hex.EncodeToString(sum[:])
	if Trusted(secret) {
		t.Fatal("unconfigured bridge accepted")
	}
	if err := Configure("", digest, func() error { return errors.New("disk") }); err == nil || Trusted(secret) {
		t.Fatal("uncommitted bridge enabled")
	}
	if err := Configure("", digest, func() error { return nil }); err != nil {
		t.Fatal(err)
	}
	if !Trusted(secret) || Trusted("wrong") {
		t.Fatal("proof boundary failed")
	}
	if Configure("", digest, func() error { return nil }) == nil {
		t.Fatal("stale configuration accepted")
	}
	if !Trace("mw_"+strings.Repeat("a", 32)) || Trace("mw_injected") {
		t.Fatal("trace format failed")
	}
	if _, err := Channels("1,2,3"); err != nil {
		t.Fatal(err)
	}
	if _, err := Channels("1,0"); err == nil {
		t.Fatal("invalid channel accepted")
	}
	tokenHash = ""
}
