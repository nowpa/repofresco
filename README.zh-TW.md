# RepoFresco（繁體中文摘要）

**把 repo 的歷史畫成海報。** 指向本機 git repository，產生一張
1200×630 SVG：節奏、作者、檔案熱點、最忙的一天。

![RepoFresco demo 海報（合成範例資料）](examples/demo.svg)

零相依：Python 3.9+ 標準函式庫加 `git`。不上網、無 telemetry、
唯讀讀取本機 repo，只寫你指定的輸出檔。Partial clone 缺物件時
直接報錯，絕不偷偷連網抓取。

```bash
git clone https://github.com/nowpa/repofresco.git
cd repofresco
python3 repofresco.py --demo -o poster.svg
python3 repofresco.py ~/code/my-project -o my-project.svg
python3 repofresco.py ~/code/my-project --year 2025 --theme light -o poster.svg
python3 repofresco.py ~/code/my-project --wrapped -o wrapped.svg
```

`--year YYYY` 只畫 UTC 作者日期在該年的 commits（海報會標示）；
`--theme light` 為淺色版。`--wrapped` 為年度回顧海報：十二個月
分桶（空月保留）、最忙月份，預設當年（UTC），可用
`--wrapped --year 2025` 指定其他年份。作者改名只認 HEAD 已提交的
`.mailmap`，未提交/被 ignore 的副本不會靜默改名；輸出覆寫
其他 worktree 或 submodule 的 tracked 檔案會先警告。完整文件（計數口徑、已知限制、競品比較、安全模型）以英文版
[README.md](README.md) 為準；本頁為摘要，如有出入以英文版為準。
GitHub social preview 只接受 PNG/JPG/GIF，SVG 需先轉檔，方式見
英文版說明。授權：MIT，見 [LICENSE](LICENSE)。

> 隱私警告：海報含作者名、檔案路徑與日期，公開前請確認。
