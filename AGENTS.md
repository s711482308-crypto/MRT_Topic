開始此專案工作前，讀取 [MRT 開發入口](.agents/skills/mrt-development/SKILL.md)，再按任務選讀其中的領域指引。

## 兩份獨立文件

- Codex 使用 `.agents/skills/mrt-development/` 精簡版，只載入本次任務所需指引。
- 人類閱讀 [完整手冊](docs/skills/mrt-development/README.md)，內容獨立維護；Codex 不預讀整份手冊。
- 專案用途、架構、契約或操作改變時，同步更新兩份對應內容；精簡版保留關鍵限制與驗證入口。

## 私人通用 skills

- 固定帳戶 `s711482308-crypto`、私人儲存庫 `s711482308-crypto/project-skills`；設定在 [.codex/remote-skills.json](.codex/remote-skills.json)。
- 讀取一律使用 `python .codex/scripts/read-remote-skills.py`，個別文件加 `--path <路徑>`；帳戶、儲存庫及 `private=true` 核對失敗即停。
- 直接使用既有 GitHub 憑證；不輸出憑證、不交給 GitMCP、不改權限。一般讀取只留記憶體，不 clone 或使用舊副本。
- 預設唯讀；僅使用者明確指定同步此私人儲存庫時才更新，必要驗證暫存限本專案內並於完成後清除。MRT 專案不推送。
