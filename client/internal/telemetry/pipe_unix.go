//go:build unix

package telemetry

import "syscall"

func (t *Trace) pipe(fd int) bool {
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFIFO || syscall.SetNonblock(fd, true) != nil {
		return false
	}
	syscall.CloseOnExec(fd)
	// Borrow the dedicated fd. os.File.Write can poll and wait on EAGAIN.
	t.write = func(b []byte) (int, error) { return syscall.Write(fd, b) }
	return true
}
