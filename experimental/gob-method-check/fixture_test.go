package gob

import (
	"bytes"
	"encoding"
	"net"
	"reflect"
	"testing"
	"time"
)

type scalarR77 int

func (*scalarR77) GobEncode() ([]byte, error) { return nil, nil }
func (*scalarR77) GobDecode([]byte) error     { return nil }

type valueR77 string

func (valueR77) MarshalBinary() ([]byte, error) { return nil, nil }
func (*valueR77) UnmarshalBinary([]byte) error  { return nil }

type sliceR77 []byte

func (*sliceR77) GobEncode() ([]byte, error) { return nil, nil }

type embeddedR77 struct{ scalarR77 }

func TestImplementsInterfaceR77(t *testing.T) {
	values := []any{int(0), "", false, byte(0), float64(0), complex128(0), uintptr(0), []byte(nil), []int(nil), map[string]int(nil), [2]int{}, (chan int)(nil), (func())(nil), scalarR77(0), (*scalarR77)(nil), (**scalarR77)(nil), valueR77(""), (*valueR77)(nil), sliceR77(nil), embeddedR77{}, struct{ scalarR77 }{}, struct{ *scalarR77 }{}, struct{ valueR77 }{}, time.Time{}, net.IP(nil), bytes.Buffer{}, (*bytes.Buffer)(nil)}
	interfaces := []reflect.Type{reflect.TypeFor[GobEncoder](), reflect.TypeFor[GobDecoder](), reflect.TypeFor[encoding.BinaryMarshaler](), reflect.TypeFor[encoding.BinaryUnmarshaler](), reflect.TypeFor[encoding.TextMarshaler](), reflect.TypeFor[encoding.TextUnmarshaler]()}
	types := []reflect.Type{nil, reflect.TypeFor[error](), reflect.TypeFor[any](), reflect.StructOf([]reflect.StructField{{Name: "X", Type: reflect.TypeFor[int]()}})}
	for _, v := range values {
		types = append(types, reflect.TypeOf(v))
	}
	for _, typ := range types {
		for _, iface := range interfaces {
			got, gi := implementsInterface(typ, iface)
			want, wi := implementsInterfaceReferenceR77(typ, iface)
			if got != want || gi != wi {
				t.Fatalf("type=%v interface=%v got=%v/%d want=%v/%d", typ, iface, got, gi, want, wi)
			}
		}
	}
}
func implementsInterfaceReferenceR77(typ, gobEncDecType reflect.Type) (success bool, indir int8) {
	if typ == nil {
		return
	}
	rt := typ
	// The type might be a pointer and we need to keep
	// dereferencing to the base type until we find an implementation.
	for {
		if rt.Implements(gobEncDecType) {
			return true, indir
		}
		if p := rt; p.Kind() == reflect.Pointer {
			indir++
			if indir > 100 { // insane number of indirections
				return false, 0
			}
			rt = p.Elem()
			continue
		}
		break
	}
	// No luck yet, but if this is a base type (non-pointer), the pointer might satisfy.
	if typ.Kind() != reflect.Pointer {
		// Not a pointer, but does the pointer work?
		if reflect.PointerTo(typ).Implements(gobEncDecType) {
			return true, -1
		}
	}
	return false, 0
}
