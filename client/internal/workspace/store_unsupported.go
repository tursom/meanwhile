//go:build (!linux && !darwin && !windows) || android || ios

package workspace

import "errors"

type Store struct{}

func Open(root, key string) (*Store, error) { return nil, errors.ErrUnsupported }
func (*Store) Load(dst any) (bool, error)   { return false, errors.ErrUnsupported }
func (*Store) Save(src any) error           { return errors.ErrUnsupported }
func (*Store) Close() error                 { return errors.ErrUnsupported }
