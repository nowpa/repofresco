# RepoFresco（繁體中文摘要）

**把 repo 的歷史畫成海報。** 指向本機 git repository，產生一張
1200×630 SVG：節奏、作者、檔案熱點、最忙的一天。

![RepoFresco demo 海報（合成範例資料）](examples/demo.svg)

![動畫 demo：合成海報由深色主題淡入淺色主題](examples/demo.gif)

![RepoFresco 自身 repo 的歷史海報（真實資料，由 RepoFresco 自己繪製）](examples/self.svg)

*上圖為真實 dogfood 輸出：2026-12-26 以
`python3 repofresco.py . -o examples/self.svg` 繪製本 repo；
為快照，數字隨 repo 成長而變，於發布時重新產生，非每 commit 更新。
demo 海報與 GIF 則為合成範例資料，非真實 repo。*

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

GitHub Actions：tree 內有 composite `action.yml`，可用 git ref
引用；Marketplace 上架文案與清單已備妥於
[docs/marketplace.md](docs/marketplace.md)，尚未上架、不宣稱已上架。
OpenSSF Scorecard 已由 `.github/workflows/scorecard.yml` 執行並
公開結果（2026-12-26 首次發布），分數見英文版 README 徽章，
為公開評測、非自我宣稱。
無障礙說明見 [ACCESSIBILITY.md](ACCESSIBILITY.md)；安全政策見
[SECURITY.md](SECURITY.md)。

同作者其他專案：[CapOrClean](https://github.com/nowpa/cap-or-clean) ·
[TriggerKiln](https://github.com/nowpa/triggerkiln) ·
[GitGauntlet](https://github.com/nowpa/gitgauntlet) ·
[GridGumshoe](https://github.com/nowpa/gridgumshoe)。
