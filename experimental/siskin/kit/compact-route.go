package layer4

import (
	"context"
	"errors"
	"os"
	"time"

	"go.uber.org/zap"
)

// This opt-in path only applies to one terminal handler for each SNI matcher.
// The ordinary compiled route handles all other matcher and middleware chains.
type seMatcher interface {
	SEStaticSNI() bool
	SEParseSNI([]byte) (string, bool)
	SEMatchesSNI(string) bool
}
type seRoute struct {
	match  seMatcher
	handle NextHandler
}

func (routes RouteList) simpleTable() []seRoute {
	if !earlyMatchRelease || routes.NeedsUnreadTCP() {
		return nil
	}
	table := make([]seRoute, 0, len(routes))
	for _, r := range routes {
		if len(r.matcherSets) != 1 || len(r.matcherSets[0]) != 1 || len(r.handlers) != 1 {
			return nil
		}
		m, ok := r.matcherSets[0][0].(seMatcher)
		if !ok || !m.SEStaticSNI() {
			return nil
		}
		h := r.handlers[0]
		if opt, ok := h.(interface{ SEStaticTerminal() bool }); !ok || !opt.SEStaticTerminal() {
			return nil
		}
		table = append(table, seRoute{m, h})
	}
	return table
}

// A false return leaves both the buffer and the deadline with the caller.
// No user-controlled data can trigger a retry after the handler is entered.
func (s *Server) trySimple(cx *Connection, pooled any, cutoff time.Time) (used bool, err error) {
	if err := cx.SetReadDeadline(cutoff); err != nil {
		bufPool.Put(pooled)
		return true, err
	}
	if err := cx.prefetch(); err != nil {
		bufPool.Put(pooled)
		log := s.logger.Error
		if errors.Is(err, os.ErrDeadlineExceeded) {
			err = ErrMatchingTimeout
			log = s.logger.Warn
		}
		log("matching connection", zap.String("remote", cx.RemoteAddr().String()), zap.Error(err))
		return true, nil
	}
	name, complete := s.seTable[0].match.SEParseSNI(cx.buf)
	if !complete {
		return false, nil
	}
	cx.loan = &matchBufferLoan{owner: cx, value: pooled}
	defer cx.returnMatchBuffer()
	if err := cx.SetReadDeadline(time.Time{}); err != nil {
		return true, err
	}
	for _, r := range s.seTable {
		if !r.match.SEMatchesSNI(name) {
			continue
		}
		cx.Context = context.Background()
		_, cx.seEligible = r.handle.(interface{ SEStreamTerminal() })
		return true, r.handle.Handle(cx, nopHandler{})
	}
	return true, nil
}
