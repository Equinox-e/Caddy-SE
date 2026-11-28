package ld

import (
	"reflect"
	"testing"
)

func TestBedolagaStartupOrder(t *testing.T) {
	cases := []struct {
		name    string
		names   []string
		callees [][]int
		want    []int
	}{
		{"empty", nil, nil, []int{}},
		{"no roots", []string{"p.cold", "p.initialize"}, make([][]int, 2), []int{0, 1}},
		{"closure and cycle", []string{"p.cold", "p.helper", "p.init.0", "p.leaf", "q.cold"}, [][]int{nil, {3}, {1}, {1}, nil}, []int{1, 2, 3, 0, 4}},
		{"multiple roots", []string{"p.cold", "runtime.lookup", "p.init", "q.init.2", "q.cold"}, make([][]int, 5), []int{1, 2, 3, 0, 4}},
		{"no initializer substring", []string{"p.initializer", "p.(*T).initialize", "p.init.0"}, make([][]int, 3), []int{2, 0, 1}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got := bedolagaStartupOrder(tc.names, tc.callees)
			if !reflect.DeepEqual(got, tc.want) {
				t.Fatalf("got %v, want %v", got, tc.want)
			}
		})
	}
}
