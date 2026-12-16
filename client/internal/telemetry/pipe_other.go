//go:build !unix

package telemetry

func (*Trace) pipe(int) bool { return false }
