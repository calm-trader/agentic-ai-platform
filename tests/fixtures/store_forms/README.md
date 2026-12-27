# Old SQLite stores

Each archive came from that form's own writer and test helpers. All data is
invented. The two form 8 writers used different schemas, labelled a and b.

* Open and close an empty store for forms 5 and 6.
* For forms 7 through 9, create an action for build `first` and move it to
  waiting with an approval. Close it and, from form 8, call `back_up` as
  `ops`. For `log`, exit the worker with `os._exit(0)` before closing.
* For `upgrade`, open the closed form 7 waiting store with writer 8a and
  exit the same way. Keep the database, WAL and shared memory together.
* With 8a, separately reverse a held refund, change an address, deny a
  refund and retry the first completed list item. End each run, advance
  five days, dispose under one-day retention and verify the chain.

The tests copy the requested files before SQLite can change them.
