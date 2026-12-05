# MRT Server

本機影片與攝影機分析服務，提供可擴充的資料流節點及 TypeScript 工作台。

## 啟停

需要 Python 3.10+、Node.js 22.12+。在專案根目錄執行：

```powershell
.\start.ps1
```

正常停止在服務終端按 Ctrl+C；需要從另一個終端停止時執行：

```powershell
.\stop.ps1
```

預設工作台位址為 [MRT 工作台](http://127.0.0.1:8765)。環境、啟停參數、工作台操作及驗證命令見 [操作指引](docs/skills/mrt-development/references/operations.md)。

## 文件入口

- 開發與操作流程見[完整開發手冊](docs/skills/mrt-development/README.md)。Codex 的專案指引見 [AGENTS.md](AGENTS.md)。
- 目前的分析流程見 [pipeline.json](assets/backend/pipeline.json)，節點套件與模型資源見[節點目錄](nodes/README.md)。
