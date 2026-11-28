package ld

import (
	"cmd/link/internal/loader"
	"cmd/link/internal/sym"
	"sort"
	"strings"
)

// bedolagaStartupOrder keeps initialization code and its direct-call closure
// together, preserving the previous order inside both partitions. Membership
// does not remove symbols, change call targets, or claim to identify hot code.
func bedolagaStartupOrder(names []string, callees [][]int) []int {
	selected := make([]bool, len(names))
	var pending []int
	for i, name := range names {
		if strings.HasPrefix(name, "runtime.") || strings.HasSuffix(name, ".init") || strings.Contains(name, ".init.") {
			selected[i] = true
			pending = append(pending, i)
		}
	}
	for len(pending) > 0 {
		i := pending[len(pending)-1]
		pending = pending[:len(pending)-1]
		for _, callee := range callees[i] {
			if !selected[callee] {
				selected[callee] = true
				pending = append(pending, callee)
			}
		}
	}
	order := make([]int, 0, len(names))
	for _, partition := range []bool{true, false} {
		for i := range names {
			if selected[i] == partition {
				order = append(order, i)
			}
		}
	}
	return order
}

func bedolagaOrderText(ldr *loader.Loader, text []loader.Sym) []loader.Sym {
	names := make([]string, len(text))
	indices := make(map[loader.Sym]int, len(text))
	for i, s := range text {
		names[i] = ldr.SymName(s)
		indices[s] = i
	}
	callees := make([][]int, len(text))
	for i, s := range text {
		relocs := ldr.Relocs(s)
		for j := 0; j < relocs.Count(); j++ {
			reloc := relocs.At(j)
			if !reloc.Type().IsDirectCall() {
				continue
			}
			if index, ok := indices[reloc.Sym()]; ok {
				callees[i] = append(callees[i], index)
			}
		}
	}
	order := bedolagaStartupOrder(names, callees)
	result := make([]loader.Sym, len(text))
	rank := make(map[loader.Sym]int, len(text))
	for i, original := range order {
		result[i] = text[original]
		rank[text[original]] = i
	}
	// A compile unit can span both partitions. Keep its Textp list in the
	// same address order as the global list. DWARF builds are not modified.
	seenUnits := make(map[*sym.CompilationUnit]bool)
	for _, s := range text {
		unit := ldr.SymUnit(s)
		if unit == nil || len(unit.Textp) < 2 || seenUnits[unit] {
			continue
		}
		seenUnits[unit] = true
		sort.SliceStable(unit.Textp, func(i, j int) bool { return rank[unit.Textp[i]] < rank[unit.Textp[j]] })
	}
	return result
}
