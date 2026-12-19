package main

import (
	"mw/internal/flow"
	"os"
)

func main() { os.Exit(flow.Run(os.Args[1:], os.Stdin, os.Stdout, os.Stderr)) }
