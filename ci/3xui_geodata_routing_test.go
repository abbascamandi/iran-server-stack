package service

import (
	"encoding/json"
	"os"
	"slices"
	"testing"

	"github.com/mhsanaei/3x-ui/v3/internal/xray"
)

// This fixture mirrors the production routing references without carrying
// production users, credentials, or unrelated outbound configuration.
func TestIranServerStackRoutingGeodataNamesBothIranAssets(t *testing.T) {
	t.Setenv("XUI_BIN_FOLDER", t.TempDir())
	unsetXrayAssetLocation(t)

	const raw = `{
		"routing": {
			"rules": [
				{
					"type": "field",
					"ip": ["ext:geoip_IR.dat:ir"],
					"outboundTag": "direct"
				},
				{
					"type": "field",
					"domain": ["ext:geosite_IR.dat:ir"],
					"outboundTag": "direct"
				}
			]
		}
	}`

	var cfg xray.Config
	if err := json.Unmarshal([]byte(raw), &cfg); err != nil {
		t.Fatalf("unmarshal routing fixture: %v", err)
	}

	got := missingGeofiles(&cfg)
	want := []string{"geoip_IR.dat", "geosite_IR.dat"}
	if !slices.Equal(got, want) {
		t.Fatalf("missingGeofiles = %q, want %q", got, want)
	}

	for _, name := range want {
		if _, exists := geofileAllowlist[name]; !exists {
			t.Errorf("%s is not present in the v3.13.0 download allowlist", name)
		}
	}
}
