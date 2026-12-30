# trawl

trawl is a small full-text search engine written in Python 3.12 with the standard library only.
Its index lives in a *store* of named files, and a meter on the store counts every cell that is
read or written, so the cost of an operation is a reproducible number.

It has:

- documents under keys, added, replaced and deleted, visible after `commit()`;
- immutable segments with dead-document marks, merged on request;
- queries as small trees: words, phrases, conjunctions, disjunctions with a minimum number of
  matches, best-of, exclusion, unscored and boosted parts;
- BM25 ranking in whole numbers, paging with `after`, and counting.

The behaviour of every call is specified in [docs/CONTRACT.md](docs/CONTRACT.md).

## Usage

```python
from trawl import AllOf, Index, Phrase, Store, Term

store = Store()
index = Index.create(store)
index.add("a", "The old stone bridge crosses the river.")
index.add("b", "A river of stone.")
index.commit()

for hit in index.search(AllOf(Term("river"), Term("stone")), k=10):
    print(hit.key, hit.score)

print(index.count(Phrase("stone", "bridge")))  # 1

store.save("library.json")
index = Index.open(Store.load("library.json"))
```

`index.segments` describes the segments, and `index.merge(start, stop)` replaces a slice of them
by one segment with the live documents. `store.meter.read`, `.written` and `.total` tell what
has been transferred since `store.meter.reset()`.

## Command line

```
python -m trawl top [--documents N]       best documents for either of two common words
python -m trawl both [--documents N]      documents with a rare and a common word
python -m trawl replace [--documents N]   replace one document and commit
python -m trawl merge [--segments S]      merge all segments
python -m trawl index PATH FILE...        add text files to the index kept at PATH
python -m trawl search PATH WORD...       documents at PATH that contain all the words
```

The first four build a made-up corpus, the same on every run, and print its size, the first
results and the number of cells read.

## File layout

The file `manifest` holds the format number, the number of the next document, the number of the
next segment and, for each segment, its name, its lowest and highest document number and the
sizes of its parts. Each segment `sN` has these files:

| file | content |
|---|---|
| `sN.documents` | number, key and length of each document |
| `sN.forward` | number and different words of each document |
| `sN.words` | the dictionary: word, number of postings, where its postings and positions start |
| `sN.postings` | number, count and length for each document that contains a word |
| `sN.positions` | the positions of the words, in the order of the postings |
| `sN.dead` | numbers of the dead documents |

Segment files are written once; only `dead` and `manifest` are ever replaced.

## Development

```
python -m pytest
ruff check .
ruff format --check .
mypy
```

## License

MIT, see [LICENSE](LICENSE).
