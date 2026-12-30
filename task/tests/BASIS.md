# 隐藏测试依据表

`hidden/test_hidden.py` 有 14 条测试，场景在 `cases.py`，随机程序在 `programs.py`。每次调用都做两种检查：

- **行为**：返回值、`len`、`segments` 与 `model.py` 一致（`BehaviourError`）。
- **成本**：计量器读数不超过 `model.py` 按契约第 5、6 节为这一次调用算出的上限（`CostError`）。提交、合并、空间的上限只在 test_11、12、14 检查，这样只修好查询的解不会因为提交成本而在别的主题上也失分。读类调用量两遍：在 `store.copy()` 上新打开的 `Index`，和一直在用的 `Index`（契约第二部分开头：“It holds for an `Index` that was just opened as well as for one that has been in use”）。

**`model.py` 是只凭 `docs/CONTRACT.md` 写成的独立模型**，编写时没有读过参考实现，两者不共享代码。契约有细微余地的三处，模型一律取较宽的读法（见文件头说明）。没有任何断言涉及文件名、文件格式、异常文字或运行时间；处理器时间上限（每条测试 200 秒）只用来停掉卡死的程序，题面写明 “no call may take minutes”。

下表的英文引文逐字取自契约或题面（仅去掉换行）。

| 测试 | 检查什么 | 依据 |
|---|---|---|
| test_01_words_and_open | 分词与 count(Term) 的结果；大词典里查一个词、打开索引、对单个词计数的读取量；非法参数 | “for each word of the query and each segment: 200 + 24 * lb(number of different words in the segment)”；“`Index.open` reads at most 16 cells per segment and 64 more”；“`count(Term(w))` reads at most what the first item of 5.2 allows”；“raises `ValueError`”；“`tokenize(text)` gives its words, in order” |
| test_02_top_k_any | 好文档在后部、中部、多处时，前 k 名的读取量 | “A number d is *promising* at level j if the query is possible there with a bound that is higher than s, or that is equal to s if d <= e”；“for each group of level 1 or higher, of a word of the query, that covers a promising number of its own level”；“The ten best documents cost as much as all documents.” |
| test_03_top_k_across_segments | (s, e) 取自整个结果，不是每段各自的前 k 名 | “let (s, e) be the score and number of the last hit of its result, if that has k hits”；“indexes with several segments being much worse than the same documents in one” |
| test_04_conjunctions | 罕见词与常见词同时出现；段里没有某个词；只读覆盖候选文档的组 | “the smallest size of its queries; the leads of the query that has it”；“for each group of level 0, of a word of the query, that covers a candidate”；“A word that is in no document of the segment has no groups there.”；“A rare word does not help.” |
| test_05_at_least_and_best | `at_least` 的 leads；`BestOf` 取最高而不是求和；`Boosted` 的上界 | “leave out the `at_least - 1` queries with the largest sizes”；“the highest bound of those that are”；“with `factor` times the bound” |
| test_06_without_and_unscored | `Unscored` 分数全为 0 时按编号停下；`Without` 的结果与读取量 | “as `query`, but with the bound 0”；“or that is equal to s if d <= e”；“documents that match `query` and not `excluded`” |
| test_07_phrases | 相邻、重叠、重复词的次数；只在候选文档含全部词时读位置 | “with c = the number of such p (they may overlap)”；“a repeated word each time”；“each candidate that contains all its words, and each different word of the phrase” |
| test_08_ties_and_paging | 并列按编号；`after` 翻页；`after` 指向已不存在的文档 | “those with the same score by number, lowest first”；“only documents ranked after that place are returned; it need not be the place of a live document” |
| test_09_changing_statistics | 后来的提交改变 N、L、df 后，结果与上界都按当前值 | “For the current state, let N be the number of live documents”；“Its *ceiling* is S(w, c, n) with c the highest count of w and n the lowest length among the *live* documents in the group”；“Dead documents have no influence.” |
| test_10_deletions_lower_ceilings | 删除最好的文档后各层上界随之下降；整组、整段死亡 | “A group without live documents has no ceiling.”；“among the *live* documents in the group”；“searches that become slow again after many documents were replaced” |
| test_11_replacing_and_commit_cost | 大段里替换少量文档的成本；同一批里的先后次序；编号 | “for each document that dies and each different word in it”；“for each different key that was added or deleted since the last commit”；“The order of calls counts”；“goes on after the highest number given before the last `commit`”；“Replacing one document costs as much as the whole index is large.” |
| test_12_merging | 合并不改变结果；成本、空间、文件数；有变更待提交时合并 | “Merging changes no result of `search`, `count` and `len`.”；“It does not touch the changes that wait for a commit.”；“The `total` of a `merge` is at most 40 * the bulk of all documents in the merged segments”；“there are at most 16 files per segment and 8 more” |
| test_13_large_and_deep | 4.8 万篇时读取量只随层数增长；50 层嵌套；几百个词的查询 | “on indexes of any size”；“Queries can be nested; 50 levels must work.”；“The same query or word may occur several times, and counts each time.”；“A word or group that several parts of the query have in common is counted once.” |
| test_14_random_programs | 随机程序：每次调用的结果、段信息、读写量都与独立模型比较，三组种子 | “Both parts hold for every sequence of calls that Part I allows”；“It holds for an `Index` that was just opened as well as for one that has been in use” |
