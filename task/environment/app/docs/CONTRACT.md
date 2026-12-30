# trawl contract

This document is the reference for trawl. Part I says what the engine does; the code in this repository already does all of it. Part II says what that may cost; the
code in this repository misses most of it. Both parts hold for every sequence of calls that Part I allows, on indexes of any size.

All arithmetic on scores is on whole numbers and exact. `//` is division rounded down, `ln` the natural logarithm (`math.log`), `lb(n)` stands for `n.bit_length()`.

---

# Part I. Behaviour

## 1. Documents

**1.1** A document has a *key* (a string of 1 to 64 characters) and a text. `tokenize(text)` gives its words, in order; the *position* of a word is its index in that list. The *length* of a
document is the number of its words, and may be 0. The *count* of a word in a document is the number of its positions there.

**1.2** `Index.create(store)` starts an empty index in a store without files (`ValueError` otherwise). `Index.open(store)` opens the index that is in the store (`LookupError` if none was created there), in
the state of the last `commit` or `merge`; before the first one it is empty. Only one `Index` object at a time is used to change a store, and one that was opened before another one made a change is not used any more.

**1.3** `add(key, text)` adds a document and returns its *number*. `delete(key)` deletes the document with that key, if there is one. Adding a document whose key is in use replaces
the old document: that one is deleted. The order of calls counts: `add("a", ...)`, `delete("a")`, `add("a", ...)` leaves one document. In both methods a key that is not a string of 1 to 64 characters raises `ValueError`, and the call has no effect.

**1.4** Numbers are given in the order of the calls of `add`: 0, 1, 2, ... Every `add` takes a new number, and a document keeps its number for as long as it exists, whatever is merged. An index that is opened again
goes on after the highest number given before the last `commit`.

**1.5** `add` and `delete` have no effect on anything but the numbers until `commit()`. Until then `search`, `count`, `len` and `segments` show the state of the last `commit` or `merge`. A document that is deleted or
replaced before it was ever committed leaves no trace but its number.

**1.6** A document is *live* if it has been committed and no commit has deleted it. `len(index)` is the number of live documents.

## 2. Segments

**2.1** The committed documents are kept in *segments*. A `commit()` puts all new documents in one new segment, after the others (none if there are no new documents), and marks the documents that it deletes in the older segments as *dead*. It does not
change the segments otherwise.

**2.2** `merge(start=0, stop=None)` replaces the segments `index.segments[start:stop]` by one that has their live documents, or by none if there are no live documents. It does so also if this is a single segment. If the slice is empty, nothing
happens. It does not touch the changes that wait for a commit.

**2.3** `index.segments` is a tuple with one `SegmentInfo(first, last, documents, dead)` for each segment, in order: the lowest and highest number of its documents, how many they are, dead ones included, and how many of them are dead.
A document is *in* a segment from the time the segment was made until it is merged, dead or not. Numbers rise from segment to segment.

**2.4** Merging changes no result of `search`, `count` and `len`.

## 3. Queries

**3.1** For the current state, let N be the number of live documents, L the sum of their lengths, and df(w) the number of live documents that contain the word w. The *weight* of w is

    W(w) = floor(1000 * ln(1 + (N - df + 0.5) / (df + 0.5)))

computed in floating point in this order, and the *contribution* of w with count c in a document of length n is

    S(w, c, n) = W(w) * c * 22 * L // ((10 * c + 3) * L + 9 * n * N)

These are BM25 with k1 = 1.2 and b = 0.75, in thousandths. Dead documents have no influence.

**3.2** A query matches a set of live documents and gives each of them a score:

| query | matches | score |
|---|---|---|
| `Term(word)` | documents that contain the word | its contribution |
| `Phrase(*words)` | documents in which the words stand at positions p, p+1, p+2, ... for some p | with c = the number of such p (they may overlap): the sum of S(w, c, n) over all words given, a repeated word each time |
| `AllOf(*queries)` | documents that match all of the queries | the sum of the scores |
| `AnyOf(*queries, at_least=1)` | documents that match at least that many of the queries | the sum of the scores of those that match |
| `BestOf(*queries)` | documents that match one or more of the queries | the highest score of those that match |
| `Without(query, excluded)` | documents that match `query` and not `excluded` | that of `query` |
| `Unscored(query)` | those of `query` | 0 |
| `Boosted(query, factor)` | those of `query` | `factor` times that of `query` |

The same query or word may occur several times, and counts each time. Queries can be nested; 50 levels must work.
Written out in full, with every repeated query repeated, a query has at most 5000 parts.

**3.3** `search(query, k=10, after=None)` returns the first k matching documents (`ValueError` if k is less than 1), or all of them if there are fewer, as a list of `Hit(score, number, key)`. They are *ranked* by score, highest first, and those with the same score
by number, lowest first. With `after`, which is a `Hit` or any other pair or triple that starts with a score and a number, only documents ranked after that place are returned; it need not be the place of a live document.

**3.4** `count(query)` returns the number of matching documents.

---

# Part II. Cost

Cost is what `store.meter` counts, in cells: `read`, `written`, and their sum `total`. Each limit is for one call. It holds for an `Index` that was just opened as well as for one that has been in use, whoever wrote the store.
A cell holds one number, one word or one key; several values are not packed into one. All that is known about documents is in the files: an `Index` may remember what it has read or written, but nothing outside of it does.

## 4. Terms

**4.1** The *postings* of a word in a segment are the documents in the segment that contain it, dead ones included, by number. They are cut into *groups*: the groups of *level 0* have 16 postings each, except that the last one may have fewer. A group of
level j+1 consists of 8 groups of level j, except that the last one may have fewer. This ends with the level at which there is one group, which has all postings. At all higher levels too there is this one group (it is the same group, not another one). Its *parts* are the groups of the
level below that a group consists of; those of level 0 have none.

**4.2** A group *covers* all numbers from that of its first to that of its last posting, whether or not they belong to a document. Its *ceiling* is S(w, c, n) with c the highest count of w and n the lowest length among the *live*
documents in the group. A group without live documents has no ceiling.

**4.3** For a query, a level j and a number d in a segment, the query is *possible* or not, with a *bound* if it is:

- `Term(w)`: if d is covered by a group of w of level j that has a ceiling; the bound is the ceiling.
- `Phrase`: if `Term(w)` is possible for all its words; the bound is the sum of theirs, a repeated word each time.
- `AllOf`: if all its queries are possible; the sum of their bounds.
- `AnyOf`: if at least `at_least` of its queries are possible; the sum of the bounds of those that are.
- `BestOf`: if one or more of its queries are possible; the highest bound of those that are.
- `Without`: as `query`. `Unscored`: as `query`, but with the bound 0. `Boosted`: as `query`, with `factor` times the bound.

A word that is in no document of the segment has no groups there.

**4.4** For a call of `search`, let (s, e) be the score and number of the last hit of its result, if that has k hits. A number d is *promising* at level j if the query is possible there with a bound that is higher than s, or that is equal to s if d <= e. If the result has fewer than k
hits, and for `count`, d is promising wherever the query is possible.

**4.5** The *size* of a query in a segment is a number, and its *leads* are words:

- `Term(w)`: the number of postings of w; w.
- `Phrase`: the smallest size of its words; the word that has it.
- `AllOf`: the smallest size of its queries; the leads of the query that has it.
- `AnyOf` with n queries: leave out the `at_least - 1` queries with the largest sizes. The sum of the sizes of the others; the leads of all of them.
- `BestOf`: as `AnyOf` with `at_least=1`.
- `Without`, `Unscored`, `Boosted`: as `query`.

If sizes are equal, the query or word that comes first counts as the smaller one.

A *candidate* is a document of the segment, dead or live, that is promising at level 0 and contains a lead.

## 5. Limits for reading

**5.1** `Index.open` reads at most 16 cells per segment and 64 more. `len` and `segments` read nothing.

**5.2** `search` and `count` read at most the sum of the following, and write nothing. A word or group that several parts of the query have in common is counted once.

- for each word of the query and each segment: 200 + 24 * lb(number of different words in the segment) + 24 * (number of dead documents in the segment that contain the word),
- for each group of level 1 or higher, of a word of the query, that covers a promising number of its own level: 16 + 8 * (number of its parts),
- for each group of level 0, of a word of the query, that covers a candidate, or that belongs to a lead and covers a promising number of level 0: 16 + 5 * (number of its postings),
- for each `Phrase` in the query (equal ones count once), each candidate that contains all its words, and each different word of the phrase: 16 + 2 * (count of the word in the document),
- for each hit: 64 + 12 * lb(number of documents in its segment).

"Of its own level" means: a group of level j that covers a number that is promising at level j. The one group that has all postings of a word is, for this purpose, only of the lowest level at which it is the only one.

**5.3** `count(Term(w))` reads at most what the first item of 5.2 allows, also if the term is inside of `Unscored` or `Boosted`.

## 6. Limits for changes

The *bulk* of a document is 4 + its length. `add` and `delete` cost nothing.

**6.1** The `total` of a `commit` is at most the sum of

- 40 * the bulk of the new documents,
- for each different key that was added or deleted since the last commit, and each segment that the index has before the call: 64 + 12 * lb(number of documents in the segment),
- for each document that dies and each different word in it: 200 + 24 * lb(number of different words in the segment) + 100 * (1 + the lowest level at which the word has only one group there),
- for each segment in which a document dies: 40 * the bulk of all its dead documents, the new ones included,
- 64 for each segment that the index has before the call, and 256.

**6.2** The `total` of a `merge` is at most 40 * the bulk of all documents in the merged segments, dead ones included, plus 64 for each segment that the index has before the call, plus 256.

**6.3** After each `commit` and `merge` that changes something, the files have together at most 40 * (the bulk of all documents in the segments) + 64 * (the number of segments) + 256 cells, and there are at most 16 files per segment and 8 more.
