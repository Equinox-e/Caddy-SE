package runtime

import "unsafe"

// ITabHashFixtureR75 tests an isolated table whose objects have the same
// non-heap lifetime as real runtime itabs. It never changes the global table.
func ITabHashFixtureR75() bool {
	t := (*itabTableType)(persistentalloc(unsafe.Sizeof(itabTableType{}), 0, &memstats.other_sys))
	t.size = itabInitSize
	inter := (*interfacetype)(persistentalloc(unsafe.Sizeof(interfacetype{}), 0, &memstats.other_sys))
	inter.Type.Hash = 37
	for i := uint32(0); i < 64; i++ {
		typ := (*_type)(persistentalloc(unsafe.Sizeof(_type{}), 0, &memstats.other_sys))
		typ.Hash = i*512 + 17
		if i == 0 {
			typ.Hash = 0
		}
		m := (*itab)(persistentalloc(unsafe.Sizeof(itab{}), 0, &memstats.other_sys))
		m.Inter, m.Type = inter, typ
		if i%2 == 0 {
			m.Hash = typ.Hash
		} // static, including a zero hash
		t.add(m)
		t.add(m)
		if t.count != uintptr(i+1) || t.find(inter, typ) != m {
			return false
		}
	}
	return true
}

// ITabStaticHashesR75 checks the compiler premise for every loaded static itab.
func ITabStaticHashesR75() (int, bool) {
	count := 0
	for _, md := range activeModules() {
		for p, end := md.types+md.itaboffset, md.types+md.itaboffset+md.itabsize; p < end; {
			m := (*itab)(unsafe.Pointer(p))
			if m.Hash != m.Type.Hash {
				return count, false
			}
			count++
			p += uintptr(m.Size())
		}
	}
	return count, count > 0
}
