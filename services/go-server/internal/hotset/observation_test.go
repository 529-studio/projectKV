package hotset

import "testing"

// TestRecordableObservation pins the single production history gate (Issue #441
// scope 3). Each exclusion guards a distinct data-quality defect; if any of them
// regresses, the coverage harness would still pass while production silently
// records fabricated or degraded observations.
func TestRecordableObservation(t *testing.T) {
	tests := []struct {
		name string
		v    Verdict
		want bool
	}{
		{
			name: "onnx traffic observation is recordable",
			v:    Verdict{Severity: SeverityModerate, Source: "onnx"},
			want: true,
		},
		{
			name: "vlm severity label is recordable",
			v:    Verdict{Severity: SeverityHeavy, Source: "vlm"},
			want: true,
		},
		{
			name: "frozen or stale observation is rejected",
			v:    Verdict{Severity: SeverityModerate, Source: "onnx", Stale: true},
			want: false,
		},
		{
			name: "unknown verdict is rejected even from onnx",
			v:    Verdict{Severity: SeverityUnknown, Source: "onnx"},
			want: false,
		},
		{
			name: "mock verdict is rejected",
			v:    Verdict{Severity: SeverityClear, Source: "mock"},
			want: false,
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			if got := RecordableObservation(tc.v); got != tc.want {
				t.Fatalf("RecordableObservation(%+v) = %v, want %v", tc.v, got, tc.want)
			}
		})
	}
}
