# CLI Offload

Project-owned external CLI offloading skills kept outside the `mattpocock/skills` synchronization boundary.

- [`cli-worker`](cli-worker/SKILL.md) — Offload secondary, fresh-context subagent, or high-token-volume work to local Claude CLI or Codex CLI in codebase-blind, read-only, or isolated git worktree modes while keeping orchestration and verification on Gemini.
- [`cross-review`](cross-review/SKILL.md) — Run parallel adversarial cross-model review with Claude CLI and Codex CLI on a diff, branch, or critical module, then verify and deduplicate findings on Gemini.

---

## 兩表聯動總矩陣（任務分級 `L0–L4` × 模型分級 `0× / 1× / 2× / 4×`）

這套外包機制採用 **「兩階段自動派工」**：
- **第一階（任務分級 `L0–L4`）**：決定 **要不要外包、交給誰、套用哪種隔離權限（`--mode`）與併發上限**。
- **第二階（模型分級 `0× / 1× / 2× / 4×`）**：決定 **進入外包後，依推理複雜度與成本比例開哪一檔型號（`--profile`）**。

| 階段 1：任務分級（管路由與權限） | 細分情境 | 階段 2：搭配模型檔（管智慧與成本） | 隔離模式與併發 | 典型用法 |
| :--- | :--- | :--- | :--- | :--- |
| **L0 原生專屬** | 瀏覽器互動、生圖、Google Workspace、`kicad-cli`、明確 `/swarm` | **不進外部 CLI 分級**（走 Antigravity 原生工具） | 原生路徑（單一 KiCad PCB 禁平行寫入） | 網頁操作交 `browser`、PCB 檢查跑 `kicad-cli` |
| **L1 本地直做**（約 60–70% 日常） | 規劃、架構決策、中小型專案（有效檔案 **< 100** 且 **< 500 KB**）閱讀、小改動（**< 20 行 / 1–3 檔**）、定向測試與最終驗收 | **Gemini 本體（`0×` 外部額度）** | 本地批次 `read_file` 與直接編輯 | 直接讀寫日常小任務、所有外包回報的最終核實 |
| **L2 大專案探索**（`>= 100` 檔或 `>= 500 KB`） | 1. 廣域粗掃、檔案定位、模組輪廓盤點<br>2. 深層呼叫鏈追蹤、架構摩擦分析 | 1. **`fast`（`1×`）**：`claude-sonnet-5.5` / `gpt-6.2-sol`（`medium`）<br>2. **`balanced`（`2×`）**：`claude-opus-5.5` / `gpt-6.2-astra`（`medium`） | 單一 `cli-worker`（預設 `claude`），`--mode readonly` | 先以 `fast` 粗掃定位（`gpt-6.2-sol` 具 500K 視窗），找到熱點再切 `balanced` 搭配 `--persist-session` + `--resume` 續挖 |
| **L3 獨立／跨模型審查**（不限專案規模） | 1. 例行 `code-review`、`design-review`、`doc-drift`<br>2. `/cross-review` 對抗式複審、安全／競態／關鍵架構審計 | 1. **`balanced`（`2×`）**：`claude-opus-5.5` / `gpt-6.2-astra`（`medium`）<br>2. **`deep`（`4×`）**：`claude-fable-5.2` / `gpt-6.2-astra`（`high`） | 最多 **1 Claude + 1 Codex** 平行（或單後端雙軸）；盲審 `--mode cold`、實碼 `--mode readonly` | 一般 PR 用 `balanced` 雙軸快審；關鍵修改跑 `/cross-review` 升到 `deep` 雙旗艦對抗 |
| **L4 大量多檔寫入**（超過 1–3 個檔案） | 1. 機械式批次作業（補大量樣板單測、批次改名、重複文件搬遷）<br>2. 跨多檔核心邏輯重構（狀態機或介面重寫） | 1. **`fast`（`1×`）**：`claude-sonnet-5.5` / `gpt-6.2-sol`（`medium`）<br>2. **`balanced`（`2×`）**：`claude-opus-5.5` / `gpt-6.2-astra`（`medium`） | 單一 `cli-worker`，`--mode worktree`（禁止與主工作樹並行編輯） | 30 支檔案補樣板測試跑 `fast + worktree`；跨多模組重構跑 `balanced + worktree`，完畢後由 Gemini 審 diff 並 `--cleanup-worktree` |

---

## 模型家族與統一版本號對照表

所有對外日誌、`--check`、`[cli-worker]` 尾標與 `history.jsonl` 一律顯示 **小寫＋小數點統一版本號**，由 `cli_worker.py` 依本機目錄（`~/.claude/cache/model-catalog` + `~/.claude.json` 與 `$CODEX_HOME/models_cache.json`）動態解析最新實機版本：

| 檔位 / 佔比定位 | Claude CLI（底層 ID 自動轉譯） | Codex CLI（動態解析最新型號） | 推理強度 (`effort`) | 相對成本比例 | 設計考量（速度 × 智慧 × 成本） |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **L1：Gemini 本體**（約 60–70%） | — | — | 原生 Plan / Execute | **`0×`** | 零冷啟動延遲與零外部額度，攔截所有日常小任務 |
| **`fast`**（外包約 35–40%） | `claude-sonnet-5.5`（`claude-sonnet-5-5`） | `gpt-6.2-sol` | `medium` | **`1×`** | 取代 `low` 防止粗掃與樣板編寫降智；`gpt-6.2-sol` 為 6.2 最新高速編碼線並具 500K context window（優於偏視覺與電腦操作的 `gpt-6.1-terra`） |
| **`balanced` 預設**（外包約 45–50%） | `claude-opus-5.5`（`claude-opus-5-5`） | `gpt-6.2-astra` | `medium` | **`2×`** | 雙邊同步升至旗艦編碼底座並節制在 `medium`，兼顧架構判斷力與延遲 |
| **`deep`**（外包約 10–15%） | `claude-fable-5.2`（`claude-fable-5-2`） | `gpt-6.2-astra` | `high` | **`4×`** | 雙頂配對等深審；刻意將預設留在 `high`，避免單回合超過 300s 逾時 |
| **手動極限／特化**（`< 5%`，非預設） | `claude-fable-5.2` / `claude-haiku-5.5` | `gpt-6.2-astra` / `gpt-6.1-terra` / `gpt-6-luna` | `xhigh` / `max` / `ultra`（`ultra` 僅限 Codex） | `≥ 8×` | 手動 `--model` / `--effort` 覆寫（需調高 `--timeout 600`）；帶圖片 UI 審查可手動指定 `--model terra` |

---

## 三條串聯與防呆原則

1. **頭尾閉環都在 L1（Gemini `0×`）**：陌生專案先以零額度 `--scan-size` 判定是否跨越 `100` 檔／`500 KB` 門檻；外包回傳的任何檔案路徑與行號一律視為不可信資料，必須由 Gemini 做 **±20 行精準片段讀取** 核實、審閱 worktree diff 並執行定向測試後才可採納。
2. **權限跟任務層走、檔位跟難度走**：L3 盲審鎖在 `--mode cold`、L4 多檔編修鎖在 `--mode worktree`，同一任務層依實際邏輯風險在 `fast` / `balanced` / `deep` 間切換。
3. **併發鎖與失敗不靜默降轉**：`cli_worker.py` 透過 `claude.lock` / `codex.lock` 強制 **單一供應商 concurrency = 1**（跨模型最多平行 **2** 支），且遇未登入、指令錯誤或額度耗盡時直接回報精確原因，不自動重試或偷換供應商。

---

## 常用零額度與管理指令

```bash
python skills/cli-offload/cli-worker/scripts/cli_worker.py --check
python skills/cli-offload/cli-worker/scripts/cli_worker.py --scan-size --cwd "<repo-root>"
python skills/cli-offload/cli-worker/scripts/cli_worker.py --stats --days 30
python skills/cli-offload/cli-worker/scripts/cli_worker.py --list-worktrees --cwd "<repo-root>"
python skills/cli-offload/cli-worker/scripts/cli_worker.py --cleanup-worktree <target> --cwd "<repo-root>"
```
