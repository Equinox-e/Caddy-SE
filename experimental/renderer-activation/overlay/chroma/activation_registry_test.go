package chroma

import (
	"sync"
	"sync/atomic"
	"testing"
)

func activationLexer(name, alias string) Lexer {
	return MustNewLexer(&Config{Name: name, Aliases: []string{alias}}, func() Rules { return Rules{"root": {{`.+`, Text, nil}}} })
}

func TestLazyRegistryActivationOrderAndReplacement(t *testing.T) {
	embeddedA, embeddedB := activationLexer("A", "alpha"), activationLexer("B", "beta")
	manualA, manualC := activationLexer("A", "alpha"), activationLexer("C", "gamma")
	calls := 0
	reg := NewLazyLexerRegistry(func(ready *LexerRegistry) { calls++; ready.Register(embeddedA); ready.Register(embeddedB) })
	reg.Register(manualA)
	reg.Register(manualC)
	if calls != 0 || len(reg.Lexers) != 2 {
		t.Fatal("population was not deferred")
	}
	if reg.Get("alpha") != manualA || reg.Get("beta") != embeddedB || reg.Get("gamma") != manualC {
		t.Fatal("registration replacement changed")
	}
	if calls != 1 || len(reg.Lexers) != 3 || reg.Lexers[0] != manualA || reg.Lexers[1] != embeddedB || reg.Lexers[2] != manualC {
		t.Fatal("registration order changed")
	}
	reg.Initialize()
	if calls != 1 {
		t.Fatal("repeated initialization")
	}
}

func TestLazyRegistryConcurrentActivation(t *testing.T) {
	var calls atomic.Int32
	lexer := activationLexer("A", "alpha")
	reg := NewLazyLexerRegistry(func(ready *LexerRegistry) { calls.Add(1); ready.Register(lexer) })
	var wg sync.WaitGroup
	for i := 0; i < 32; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for j := 0; j < 16; j++ {
				if reg.Get("alpha") != lexer || len(reg.Names(false)) != 1 {
					t.Error("registry read lost a lexer")
				}
			}
		}()
	}
	wg.Wait()
	if calls.Load() != 1 {
		t.Fatal("initializer did not run exactly once")
	}
}
