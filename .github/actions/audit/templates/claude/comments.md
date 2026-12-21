## Comments

What follows is about explanatory prose in hand-written C++. A license header, an `#endif` naming
its guard, the note saying what an `#include` was needed for, and a tool directive — `NOLINT`,
`IWYU pragma`, `GCOVR_EXCL_LINE`, `clang-format off` — are none of them prose, and none of them
bound by these rules. Other file types use their own comment syntax and are not covered at all.

- **One line each.** A comment is a single `//` line. Never continue it onto a second. A note that
  will not fit is carrying something that belongs in a name, a type, or a document; put it there
  rather than wrapping it across lines.
- **120 columns, indentation included.** This is a limit on a line that *is* a comment.
  `.clang-format` sets `ColumnLimit: 0` and will not wrap for you, so this is yours to hold. Code
  lines have no such limit and routinely run past it, and a comment trailing one inherits the room
  the code took: what is measured is the comment's own line, never the statement it annotates.
- **Self-contained.** Name no file in this repository, no issue or pull request, and no other
  comment — not design.md, not "as above", not "which X already records". A reader who has only the
  lines in front of them must be able to act on it. A standard clause, a paper number or another
  fixed outside citation is not a reference of that kind: it names the authority for a constraint
  the code cannot otherwise justify, and it stays valid wherever the line ends up.
- **Prefer a name.** Rename the variable, extract the function, or tighten the type before reaching
  for prose. The best comment is the one a good name made unnecessary.
- **Declarative, and about the code as it stands.** Say what the code does, not what it used to do
  or why it changed: no "used to", "no longer", "once answered", "now that X is gone". A reader
  cannot see the version you are contrasting with. History is in the commit logs.

Shorten to the claim the code cannot make for itself. A measurement, a standard citation or a
rejected alternative earns its line when it says why this code is the way it is; the reasoning that
led there belongs in a document or in the commit that made the change.
