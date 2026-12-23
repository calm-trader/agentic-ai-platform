"""The static checker: finds routes around the guard, and weak declarations.

``lint_paths`` reads source files. ``lint_app`` reads a built ``AppSpec``. Neither
imports or runs the code it reads. Rule ids are in ``catalogue.py``: CWL0 is about
the run itself, CWL1 about source, CWL2 about declarations.

What a clean report means
-------------------------
No listed library, authority type or guard internal is used in a way this reader can
follow outside a handler. It catches mistakes and shortcuts. It follows renamed
imports, ``getattr`` with a fixed name, helpers and wrappers in other files,
decorators, attributes, lambdas and functions passed as values.

What it cannot promise
----------------------
Nobody can prove by reading Python that code will not do something. A developer who
wants to hide a call from this checker can. Process separation, network rules and
credentials that only the guard holds are what stop that. Known gaps, each kept as a
file in ``tests/lint_cases/limits`` so this list stays true:

* a library that is not in the list. Name in-house clients in
  ``AppSpec.extra_outbound``;
* a client of unknown type that arrives as a parameter, in code outside a handler.
  Building it is reported, if that happens in a file that was read;
* the place where a function is taken out of a dictionary. Putting it in is reported;
* plain file writes, for example to a shared folder that another system collects;
* a protected value inside an exception message, or in another system's reply;
* a retry that happens elsewhere, such as a queue that delivers a message again;
* a new key from a function of the project, a retry through a callable that was handed
  in, and a refusal that ``dispatch`` returned and nobody looked at;
* a verifier or reconciler that works out its answer without asking the other system.

A read that changes something (CWL215) is seen through the same list. A handler can still
change memory, a file or an ORM object, or use an unlisted client.

It does not read installed packages, notebooks or compiled files (CWL004 lists the
last two). It cannot tell whether a handler does what its summary says, whether a
verifier checks anything real, or whether ``writes_facts`` is complete. When it cannot
follow how a handler was named, it treats the function as outside: an extra finding,
not a missed one. CWL116 to CWL121, CWL206 and CWL210 are judgments by pattern and
will sometimes be wrong, which is what waivers with a reason are for.
"""

from .catalogue import RULES, RuleInfo
from .declarations import lint_app
from .report import Finding, LintReport, Severity, Waiver
from .source import lint_paths

__all__ = [
    "RULES",
    "Finding",
    "LintReport",
    "RuleInfo",
    "Severity",
    "Waiver",
    "lint_app",
    "lint_paths",
]
