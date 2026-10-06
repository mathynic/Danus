"""danus.authoring — shared primitives for the artifact renderers.

Both ``danus.write_paper`` (the publication LaTeX paper) and
``danus.human_summary`` (the reader-facing progress report) are peer renderers:
each drives a **one-shot isolated Pi agent** over a fully embedded, scrubbed prompt
and returns small, honest results (paths + status + flags, never the artifact
body). This module owns the machinery they share:

- ``driver`` — the one-shot isolated Pi driver (empty cwd, prompt on stdin, Pi
  stdout as artifact). Offline runs have no tools or ambient resources; each
  renderer supplies an explicit service-specific model and thinking assignment.
- ``common`` — the shared pure primitives: project resolution + path-escape
  validation, prompt section wrapping, verbatim fixed/project file reads, the
  frontmatter-stripping body scrub, the honesty outcome classifier, and a generic
  leak scanner (patterns supplied by the caller).

Neither module touches the network or writes files; everything here is testable
in isolation.
"""

from __future__ import annotations
