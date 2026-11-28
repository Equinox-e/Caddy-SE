package runtime

import "unsafe"

func TypeIndexR79MatchesWalk() (int, bool, bool) {
	md := &firstmoduledata
	got := moduleTypelinks(md)
	position := 0
	for td, end := md.types+8, md.types+md.typedesclen; td < end; {
		td = alignUp(td, 8)
		if position >= len(got) || got[position] != (*_type)(unsafe.Pointer(td)) {
			return position, len(md.typelinksindex) != 0, false
		}
		if len(md.typelinksindex) != 0 && uintptr(md.typelinksindex[position]) != td-md.types {
			return position, true, false
		}
		td += uintptr(got[position].DescriptorSize())
		position++
	}
	return position, len(md.typelinksindex) != 0, position == len(got)
}
