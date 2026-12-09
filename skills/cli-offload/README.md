# CLI Offload

Project-owned external CLI offloading skills kept outside the `mattpocock/skills` synchronization boundary.

- [`cli-worker`](cli-worker/SKILL.md) — Offload large implementations (`>= 4` files or `>= 300` LOC), fresh-context subagent reviews, and high-token codebase sweeps to local Claude CLI or Codex CLI while Gemini owns planning, architectural contracts, and final verification.
- [`cross-review`](cross-review/SKILL.md) — Run parallel adversarial cross-model review with Claude CLI and Codex CLI on a diff, branch, or critical module, then verify and deduplicate findings on Gemini.

---

## 兩表聯動總矩陣（任務分級 `L0–L4` × 模型分級 `0× / 1× / 2× / 4×`）

這套外包機制採用 **「兩階段自動派工」**：
- **第一階（任務分級 `L0–L4`）**：決定 **要不要外包、交給誰、套用哪種隔離權限（`--mode`）與併發上限**。**讀取規模（L2）與寫入規模（L4）各自獨立判定。**
- **第二階（模型分級 `0× / 1× / 2× / 4×`）**：決定 **進入外包後，依推理複雜度與成本比例開哪一檔型號（`--profile`）**。

| 階段 1：任務分級（管路由與權限） | 細分情境 | 階段 2：搭配模型檔（管智慧與成本） | 隔離模式與併發 | 典型用法 |
| :--- | :--- | :--- | :--- | :--- |
| **L0 原生專屬** | 瀏覽器互動、生圖、Google Workspace、`kicad-cli`、明確 `/swarm` | **不進外部 CLI 分級**（走 Antigravity 原生工具） | 原生路徑（單一 KiCad PCB 禁平行寫入） | 網頁操作交 `browser`、PCB 檢查跑 `kicad-cli` |
| **L1 本機直做** | 規劃、架構契約、中小型專案（有效檔案 **`< 100`** 且 **`< 500 KB`**）閱讀、小改動（**`1–3 檔` 且 `< 300 行`**）、預設 `code-review`／`design-review`／`doc-drift`／`research`（原生工具與子代理）、定向測試與最終驗收 | **Gemini 本體（`0×` 外部額度）** | 本機批次 `read_file`、原生子代理與直接編輯 | 規劃與定案介面、日常小修補、預設審查與研究、所有外包回報的最終核實 |
| **L2 大專案探索**（`>= 100` 檔或 `>= 500 KB`） | 1. 廣域粗掃、檔案定位、模組輪廓盤點<br>2. 深層呼叫鏈追蹤、架構摩擦分析（`improve-codebase-architecture`；`research` 預設留原生，大專案內部深挖須先詢問允許或由使用者明確指定） | 1. **`fast`（`1×`）**：`claude-sonnet-5.5` / `gpt-6.2-sol`（`medium`）<br>2. **`balanced`（`2×`）**：`claude-opus-5.5` / `gpt-6.2-astra`（`medium`） | 單一 `cli-worker`（預設 `claude`），`--mode readonly` | 先以 `fast` 粗掃定位（`gpt-6.2-sol` 具 500K 視窗），找到熱點再切 `balanced` 搭配 `--persist-session` + `--resume` 續挖 |
| **L3 獨立／跨模型審查**（不限專案規模；審查檔案時免 Git commit） | 1. 經使用者明確指定或詢問允許後的 `code-review`、`design-review`、`doc-drift`，以及選用的 **L4 高風險異質複審**／大型 Gemini 自寫複審（上述項目皆預設不自動外包，須先詢問允許）<br>2. `/cross-review` 對抗式複審、安全／競態／關鍵架構審計（明確呼叫時直跑） | 1. **`balanced`（`2×`）**：`claude-opus-5.5` / `gpt-6.2-astra`（`medium`）<br>2. **`deep`（`4×`）**：`claude-fable-5.2` / `gpt-6.2-astra`（`high`） | 最多 **1 Claude + 1 Codex** 平行（或單後端）；盲審 `--mode cold`、實碼 `--mode readonly` | 經允許的審查與複審用 `balanced`；`code-review`／`design-review`／`doc-drift` 預設原生子代理、有需要才詢問外包；關鍵修改跑 `/cross-review` 升到 `deep` 雙旗艦對抗 |
| **L4 大型實作與多檔寫入**（預估寫入 **`>= 4 檔` 或 `>= 300 行`**；不受專案檔案數門檻限制） | 1. 機械式批次作業（補大量樣板單元測試、批次改名、重複檔案搬移）<br>2. **全新功能／MVP 實作、跨多檔核心邏輯重構、大型獨立前端／解析器模組** | 1. **`fast`（`1×`）**：`claude-sonnet-5.5` / `gpt-6.2-sol`（`medium`）<br>2. **`balanced`（`2×`）**：`claude-opus-5.5` / `gpt-6.2-astra`（`medium`） | 單一 `cli-worker`，預設 `--mode worktree`；若 `--scan-size` 回報 `worktreeReady: false`（非 Git／0 commit）或需讀尚未 commit 的骨架檔則自動退回嚴格序列 `--mode edit`（禁與 Gemini 平行編輯） | 新專案 MVP 或多模組開發跑 `balanced`，設 `--timeout 600`、`--max-turns 45–60` 並依里程碑 `--persist-session` + `--resume`；完畢後由 Gemini 審 diff、跑測試（`worktree` 須 `--cleanup-worktree`） |

---

## 模型家族與統一版本號對照表

所有對外日誌、`--check`、`[cli-worker]` 尾標與 `history.jsonl` 一律顯示 **小寫＋小數點統一版本號**，由 `cli_worker.py` 依本機目錄（`~/.claude/cache/model-catalog` + `~/.claude.json` 與 `$CODEX_HOME/models_cache.json`）動態解析最新實機版本：

| 檔位／佔比定位 | Claude CLI（底層 ID 自動轉譯） | Codex CLI（動態解析最新型號） | 推理強度 (`effort`) | 相對成本比例 | 設計考量（速度 × 智慧 × 成本） |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **L1：Gemini 本體** | — | — | 原生 Plan / Execute | **`0×`** | 零冷啟動延遲與零外部額度，專責規劃、契約定案、小改動與最終驗收 |
| **`fast`** | `claude-sonnet-5.5`（`claude-sonnet-5-5`） | `gpt-6.2-sol` | `medium` | **`1×`** | 取代 `low` 防止粗掃與樣板編寫降智；`gpt-6.2-sol` 為 6.2 最新高速程式開發線並具 500K context window（優於偏視覺與電腦操作的 `gpt-6.1-terra`） |
| **`balanced` 預設** | `claude-opus-5.5`（`claude-opus-5-5`） | `gpt-6.2-astra` | `medium` | **`2×`** | 雙邊同步升至旗艦程式開發底座並節制在 `medium`，兼顧大型實作／審查判斷力與延遲 |
| **`deep`** | `claude-fable-5.2`（`claude-fable-5-2`） | `gpt-6.2-astra` | `high` | **`4×`** | 雙頂配對等深審；Codex 實測可穩守 300s 內，Claude `claude-fable-5.2` 實測常達 320–350s，建議傳 `--timeout 480`–`600`（`NotificationTimeoutSeconds >= 630`） |
| **手動輕量／特化**（非預設） | `claude-haiku-5.5`（`claude-haiku-5-5`） | `gpt-6.1-terra` / `gpt-6-luna` | `medium`（依需求） | `0.05×–1×` | 手動 `--model` 覆寫低價輕量或特化模型（`claude-haiku-5.5` 單價為 `fast` 的 `0.05×`；`gpt-6-luna` 不支援 `ultra`；`cli_worker.py` 目前未封裝 `--image` 附圖參數，帶圖審查請透過檔案路徑或原生工具） |
| **手動極限推理**（非預設） | `claude-fable-5.2` | `gpt-6.2-astra` | `xhigh` / `max` / `ultra`（`ultra` 僅限 Codex） | `≥ 8×`（相對 `fast`） | 僅限極難個案手動 `--effort` 覆寫（相對預設 effort 約 `≥ 3.5×` 額度消耗，須調高 `--timeout 600`） |

---

## 四條串聯與防呆原則

1. **頭尾閉環都在 L1（Gemini `0×`），且讀寫門檻各自獨立**：陌生專案先以零額度 `--scan-size` 同時盤點讀取規模（`100` 檔／`500 KB`）與 `worktreeReady`；即使專案很小，只要寫入達 `>= 4 檔` 或 `>= 300 行` 仍觸發 L4 外包。外包回傳的任何路徑與行號一律視為不可信資料，必須由 Gemini 做 **±20 行精準片段讀取** 核實、審閱 diff 並執行定向測試後才可採納。
2. **Plan-Exit 分流關卡與選用複審閘道**：Planner 呼叫 `exit_plan_mode` 前必須評估寫入規模，達 L4 門檻即改寫為精簡架構契約與里程碑驗收條件，並在執行計畫直接排定 `cli-worker` 實作；若觸及解析器、幾何／數學轉換、安全／驗證、並行或狀態機等高風險邏輯，於驗收後先詢問使用者是否補跑 1 支異質模型 `--mode readonly --profile balanced` 複審（未經允許不自動派發）。
3. **權限跟任務層走、檔位跟難度走**：L3 盲審鎖在 `--mode cold`、L4 寫入優先 `--mode worktree`（無 `HEAD`／非 Git／需讀尚未 commit 的骨架時自動退回嚴格序列 `--mode edit`），並設 `--timeout 600` 與里程碑分段；同一任務層依實際邏輯風險在 `fast` / `balanced` / `deep` 間切換。
4. **併發鎖與失敗不靜默降轉**：`cli_worker.py` 透過 `claude.lock` / `codex.lock` 強制 **單一供應商 concurrency = 1**（跨模型最多平行 **2** 支），且遇未登入、指令錯誤或額度耗盡時直接回報精確原因，不自動重試或偷換供應商。

---

## 常用零額度與管理指令

```bash
python skills/cli-offload/cli-worker/scripts/cli_worker.py --check
python skills/cli-offload/cli-worker/scripts/cli_worker.py --scan-size --cwd "<repo-root>"
python skills/cli-offload/cli-worker/scripts/cli_worker.py --stats --days 30
python skills/cli-offload/cli-worker/scripts/cli_worker.py --list-worktrees --cwd "<repo-root>"
python skills/cli-offload/cli-worker/scripts/cli_worker.py --cleanup-worktree <target> --cwd "<repo-root>"
```
