// markdown + LaTeX -> self-contained HTML (KaTeX server-rendered).
//   node md2html.js in.md out.html "Title"
// Code spans/fences and escaped \$ are protected BEFORE math stashing; math
// spans ($...$, $$...$$, \(...\), \[...\]) are stashed BEFORE markdown-it so
// markdown never mangles _ * { } inside formulas; restored + KaTeX-rendered
// after. KaTeX CSS is vendored from local node_modules (no CDN).
const fs = require('fs');
const path = require('path');
const MarkdownIt = require('markdown-it');
const katex = require('katex');

const [, , inF, outF, title] = process.argv;
let text = fs.readFileSync(inF, 'utf8');
const md = new MarkdownIt({ html: false, linkify: true, breaks: false });

const escapeHtml = (s) =>
  String(s || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');

// 1) Protect fenced code blocks and inline code spans before touching $ or \.
const codeStore = [];
const stashCode = (raw) => {
  codeStore.push(raw);
  return `@@CODE${codeStore.length - 1}@@`;
};
text = text.replace(/(^|\n)(`{3,}|~{3,})[^\n]*\n[\s\S]*?\n\2[ \t]*(?=\n|$)/g, (m) => stashCode(m));
text = text.replace(/`[^`\n]+`/g, (m) => stashCode(m));

// 2) Protect escaped \$ outside code so currency/literal dollars are not parsed as math.
const DOLLAR_TOKEN = '@@ESCAPEDDOLLAR@@';
text = text.replace(/\\\$/g, DOLLAR_TOKEN);

// 3) Protect math so markdown doesn't mangle _ * { } | inside formulas.
const mathStore = [];
const stashMath = (tex, disp) => {
  mathStore.push({ tex, disp });
  return `@@MATH${mathStore.length - 1}@@`;
};
text = text.replace(/\\\[([\s\S]+?)\\\]/g, (_, x) => stashMath(x, true));
text = text.replace(/\$\$([\s\S]+?)\$\$/g, (_, x) => stashMath(x, true));
text = text.replace(/\\\(([\s\S]+?)\\\)/g, (_, x) => stashMath(x, false));
text = text.replace(/\$([^\n$]+?)\$/g, (_, x) => stashMath(x, false));

// 4) Restore code spans/fences and literal $ before markdown-it renders structure.
text = text.replace(new RegExp(DOLLAR_TOKEN, 'g'), '$');
text = text.replace(/@@CODE(\d+)@@/g, (_, i) => codeStore[Number(i)]);

let body = md.render(text);
let katexErrors = 0;
body = body.replace(/@@MATH(\d+)@@/g, (_, i) => {
  const { tex, disp } = mathStore[Number(i)];
  try {
    return katex.renderToString(tex, { displayMode: disp, throwOnError: true });
  } catch (e) {
    katexErrors += 1;
    try {
      return katex.renderToString(tex, { displayMode: disp, throwOnError: false });
    } catch (e2) {
      return `<code>${escapeHtml(tex)}</code>`;
    }
  }
});

// Vendor the KaTeX CSS from the local install (offline; no CDN). katex.min.css
// references its sibling dist/fonts/, so a file:// link to it renders fully local.
let katexHref = '';
try {
  const cssPath = path.join(path.dirname(require.resolve('katex')), 'katex.min.css');
  if (fs.existsSync(cssPath)) katexHref = 'file://' + cssPath;
} catch (e) { /* leave empty; math still renders, only unstyled */ }

const css = `
body{font-family:"STIX Two Text","Georgia","Noto Serif","Noto Serif CJK SC","Songti SC",serif;font-size:11.5pt;line-height:1.7;color:#1a202c;max-width:760px;margin:0 auto;padding:24px 8px;}
h1{font-size:20pt;border-bottom:2px solid #e2e8f0;padding-bottom:8px;margin:0 0 14px;}
h2{font-size:15pt;margin:22px 0 8px;color:#1e293b;border-bottom:1px solid #eef2f7;padding-bottom:4px;}
h3{font-size:12.5pt;margin:16px 0 6px;color:#334155;} h4{font-size:11.5pt;margin:12px 0 4px;color:#475569;}
p{margin:0 0 9px;} ul,ol{margin:5px 0 9px;padding-left:22px;} li{margin:3px 0;}
code{background:#f1f5f9;padding:1px 5px;border-radius:4px;font-size:.9em;}
pre{background:#f8fafc;border:1px solid #e2e8f0;padding:10px 12px;border-radius:6px;overflow-x:auto;}
blockquote{border-left:3px solid #cbd5e1;margin:9px 0;padding:2px 14px;color:#475569;}
table{border-collapse:collapse;margin:10px 0;font-size:10.5pt;width:100%;} th,td{border:1px solid #cbd5e1;padding:5px 10px;text-align:left;vertical-align:top;} th{background:#f1f5f9;}
.katex{font-size:1.04em;} .katex-display{margin:10px 0;overflow-x:auto;overflow-y:hidden;}
@media print{
  h1,h2,h3,h4{break-after:avoid;page-break-after:avoid;}
  pre,blockquote,table,.katex-display{break-inside:avoid;page-break-inside:avoid;}
  tr{break-inside:avoid;page-break-inside:avoid;}
}
@page{margin:18mm 16mm;}`;

const link = katexHref ? `<link rel="stylesheet" href="${katexHref}">` : '';
const html = `<!doctype html><html><head><meta charset="utf-8">
${link}
<title>${escapeHtml(title)}</title><style>${css}</style></head><body class="md">${body}</body></html>`;
fs.writeFileSync(outF, html);
if (katexErrors > 0) {
  console.error(`md2html: WARNING: ${katexErrors} KaTeX formula error(s) in ${inF}`);
}
console.log('wrote', outF, html.length, 'chars', `(katex_errors=${katexErrors})`);
