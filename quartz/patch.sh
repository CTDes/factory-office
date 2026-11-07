#!/bin/sh
# factory-office · adapt a Quartz checkout for the office (run from its root, in the image build).
# Mermaid is served by the wiki origin at /_assets/mermaid/ instead of cdnjs, and the cdnjs
# preconnect goes: wiki pages load nothing from other hosts (ADR 0003). Fails if Quartz changed.
set -eu
CDN="https://cdnjs.cloudflare.com/ajax/libs/mermaid/11.4.0/mermaid.esm.min.mjs"
grep -q "$CDN" quartz/components/scripts/mermaid.inline.ts
# An expression, not a literal: esbuild would try to bundle a literal local path.
sed -i.bak "s#\"$CDN\"#new URL(\"/_assets/mermaid/mermaid.esm.min.mjs\", window.location.origin).href#" \
  quartz/components/scripts/mermaid.inline.ts
grep -q '/_assets/mermaid/mermaid.esm.min.mjs", window.location.origin' quartz/components/scripts/mermaid.inline.ts
grep -q 'rel="preconnect" href="https://cdnjs.cloudflare.com"' quartz/components/Head.tsx
sed -i.bak '/rel="preconnect" href="https:\/\/cdnjs.cloudflare.com"/d' quartz/components/Head.tsx
rm -f quartz/components/scripts/mermaid.inline.ts.bak quartz/components/Head.tsx.bak
! grep -rq "cdnjs.cloudflare.com" quartz/components
