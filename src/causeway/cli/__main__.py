"""``python -m causeway.cli``, for where the ``causeway`` script is not on the path."""

from . import main

raise SystemExit(main())
