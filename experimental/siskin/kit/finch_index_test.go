package reflect
import ("internal/abi"; "unsafe")

// The dense implementation is also used for multiple linked modules.
func SEIndexAudit(seed, nway int) (int, int, string) {
	base, size := seTypeRegion()
	if base == nil {
		return 0, 0, "no single module"
	}
	first, rest := compiledTypelinks()
	if len(rest) > 0 || len(first) < 128 {
		return 0, 0, "bad dense table"
	}
	compare := func(name string) bool {
		got, ok := seTypeSearch(base, size, name)
		if !ok {
			return false
		}
		want := seDenseSearch(name)
		if len(got) != len(want) {
			return false
		}
		for j, item := range want {
			if got[j] != item {
				return false
			}
		}
		return true
	}
	n := 0
	for i := seed; i < len(first); i += nway {
		name := stringFor(first[i])
		if !compare(name) || !compare(name+"\x00") {
			return n, 0, "lookup failed: " + name
		}
		n++
	}
	for _, s := range []string{"", "type", "[]*uint64", "func()", "string", "\xff\xff\xff"} {
		if !compare(s) {
			return n, 0, "sentinel"
		}
	}
	offsets:=seIndexOffsets(size)
 if len(offsets)!=(len(first)+7)/8 || int(seReadIndex[3])!=len(first) || &offsets[0]!=&seReadIndex[4] {
  return n,0,"link-time index unused"
 }
 if seIndexOffsets(size+8)!=nil {return n,0,"unsupported layout accepted"}
 for i:=seed;i<len(offsets);i+=nway{
  if (*abi.Type)(unsafe.Add(base,uintptr(offsets[i])))!=first[8*i]{
   return n,0,"wrong group"
  }
 }
 return n,cap(offsets)*4,""
}
