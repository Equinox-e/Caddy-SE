"""Generate private Go build inputs for deferred Markdown assets (Caddy SE only)."""
from pathlib import Path
import json
import re
import shutil
import subprocess
import sys

module = "github.com/alecthomas/chroma/v2"
work = Path(sys.argv[1]).resolve()
# Reject dependency graph changes that would bypass the one guarded entry point.
tags = sys.argv[2] if len(sys.argv) > 2 else "nobadger,nomysql,nopgx,netgo,osusergo,se_xhttp"
graph = subprocess.check_output(
    ["go", "list", "-deps", "-tags", tags, "-f", '{{.ImportPath}} {{join .Imports " "}}', "."],
    text=True,
)
highlighter = "github.com/yuin/goldmark-highlighting/v2"
templates = "github.com/caddyserver/caddy/v2/modules/caddyhttp/templates"
for dependency, owner in [(module+"/lexers", highlighter), (module+"/styles", highlighter),
                          (highlighter, templates)]:
    consumers = {line.split()[0] for line in graph.splitlines() if dependency in line.split()[1:]}
    if consumers != {owner}:
        raise RuntimeError(f"review consumers of {dependency}: {consumers}")
source = Path(subprocess.check_output(["go", "list", "-m", "-f", "{{.Dir}}", module], text=True).strip())
if source.name != "v2@v2.24.1":
    raise RuntimeError("review Chroma version before enabling deferred assets")
ch = work / "chroma"
shutil.copytree(source, ch, copy_function=shutil.copyfile)

def replace(p, old, new):
    s = p.read_text(encoding="utf8")
    if s.count(old) != 1:
        raise RuntimeError(f"unrecognized source in {p}: {old}")
    p.write_bytes(s.replace(old, new).encode())

# Register the embedded lexers first, then the native overrides in Go init order.
p = ch / "lexers/lexers.go"
replace(p, "var GlobalLexerRegistry = func() *chroma.LexerRegistry {",
        """var GlobalLexerRegistry = chroma.NewLexerRegistry()
func LoadEmbeddedSE() {""")
replace(p, "\treturn reg\n}()", """    for _, lexer := range GlobalLexerRegistry.Lexers { reg.Register(lexer) }
    GlobalLexerRegistry = reg
    initDNSSE()
    initMYSQLSE()
    initZEDSE()
}""")
for name in ("dns","mysql","zed"):
    replace(ch / f"lexers/{name}.go", "func init() {", f"func init{name.upper()}SE() {{")

p = ch / "styles/api.go"
replace(p, "var Registry = func() map[string]*chroma.Style {",
        """var Registry map[string]*chroma.Style
func LoadEmbeddedSE() {""")
replace(p, "\treturn registry\n}()", """    Registry = registry
    Fallback = Registry["swapoff"]
    loadAliasesSE()
}""")
replace(p, 'var Fallback = Registry["swapoff"]', "var Fallback *chroma.Style")
p = ch / "styles/compat.go"
s = p.read_text(encoding="utf8")
aliases = re.findall(r'^\s*(\w+)\s+= (Registry\["[^"]+"\])$', s, re.M)
if not aliases or len(aliases) != s.count("Registry["):
    raise RuntimeError("unexpected style aliases")
replace(p,"package styles",'package styles\nimport "github.com/alecthomas/chroma/v2"')
replace(p,s[s.index("var ("):], "var (\n" + "".join(f"{n} *chroma.Style\n" for n,_ in aliases) + ")\nfunc loadAliasesSE(){\n" + "".join(f"{n} = {v}\n" for n,v in aliases) + "}\n")

# The pinned binary imports Chroma's registries only via this Markdown helper.
src = Path("../../caddy-core/modules/caddyhttp/templates/tplcontext.go").resolve()
out = work / "tplcontext.go"
shutil.copyfile(src,out)
replace(out, 'chromahtml "', '"github.com/alecthomas/chroma/v2/lexers"\n\t"github.com/alecthomas/chroma/v2/styles"\n\tchromahtml "')
replace(out, "// funcMarkdown renders", """var loadMarkdownAssetsSE = sync.OnceFunc(func() {
    lexers.LoadEmbeddedSE()
    styles.LoadEmbeddedSE()
})

// funcMarkdown renders""")
marker = "func (TemplateContext) funcMarkdown(input any) (string, error) {"
replace(out,marker,marker+"\n\tloadMarkdownAssetsSE()")
(work/"overlay.json").write_text(json.dumps({"Replace":{str(src):str(out)}}),encoding="utf8")
# Go records local replacement paths in build info even with -trimpath.
# Replacement paths are resolved relative to the original module root.
def module_path(directory):
    try:
        return "./" + directory.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return directory.as_posix()


(work/"assets.mod").write_text(Path("go.mod").read_text(encoding="utf8")+f'\nreplace {module} => "{module_path(ch)}"\n',encoding="utf8")
shutil.copyfile("go.sum",work/"assets.sum")
