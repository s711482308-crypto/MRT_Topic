# MRT Server

本機影片與攝影機分析服務及 TypeScript 工作台，提供人物追蹤、候選物品／持有人關聯及 ViT ONNX 行為辨識。通用 server library 與外部 app 策略分離；前端以原生視訊播放並繪製分析標註。

影片與鏡頭共用分段完整分析後播放：預設每段 2 秒，先緩衝 2 個完整分析片段再以原速播放，播放前段時分析後段；緩衝耗盡時先補足再恢復，短片與最後尾段可直接播放。緩衝有固定上限，不等待整部長影片；模型持續慢於原速時仍會等待分析。鏡頭原始輸入獨立暫存，完成辨識且播放讀取者用完後才清除；畫面及追蹤框使用同一影格資料。

Python 依賴與啟動限定 backend/.venv，前端依賴留在 frontend/node_modules，不使用全域安裝。

需先安裝 Python 3.10+ 與 Node.js 22.12+。

## 啟動與停止

在專案根目錄執行，工具會自動檢查環境、依賴與前端建置：

```powershell
.\start.ps1
```

開啟 [MRT 工作台](http://127.0.0.1:8765)。需要開發檢查工具時使用 `.\start.ps1 -Dev`。

正常停止在服務終端按 Ctrl+C；需要強制停止時另開 PowerShell：

```powershell
.\stop.ps1 -Port 8765
```

強制停止可中斷分析；尚未處理的鏡頭原始暫存會保留，避免持續輸入遺失。

工作台的鏡頭停止按鈕會先停止擷取，再繼續辨識與播放既有輸入。關閉服務會取消尚在等待的工作，保留未用完的原始鏡頭暫存。

自訂連接埠時，啟動與停止使用相同的 -Port。

## 程式責任

| 位置 | 責任 |
| --- | --- |
| `backend/src/server/api` | HTTP／WebSocket 輸入輸出及信令路由 |
| `backend/src/server/input` | 檔案讀取、鏡頭擷取、原始片段保留與解碼讀取者 |
| `backend/src/server/services` | 來源目錄、工作生命週期、完整分析協調與有界片段時間軸 |
| `backend/src/server/media` | WebRTC 連線、播放時鐘與逐幀 metadata 傳輸 |
| `backend/src/server/components` | 依繼承契約與設定組裝元件 |
| `backend/src/server/core` | 資源設定與共通錯誤 |
| `backend/src/server/types` | 跨功能使用的契約與資料型別 |
| `backend/src/server/utils` | 實際共用的幾何與影片工具 |
| `backend/src/app` | 可替換的模型、偵測、追蹤、關聯、行為與警示策略 |
| `frontend/src/app` | 組合功能視圖、工作狀態及使用者操作 |
| `frontend/src/features` | 來源互動、播放連線、畫框及分析資料呈現 |
| `frontend/src/shared` | 真正共用的型別、控制項、主題及多語系能力 |
| `assets` | 模型、設定、來源資源、共用樣式、語系及主題 |

## 開發技能

### 大方向

- [開發入口與全域要求](.agents/skills/mrt-development/SKILL.md)
- [後端架構邊界](.agents/skills/mrt-backend/SKILL.md)
- [前端架構與統一 UI](.agents/skills/mrt-frontend/SKILL.md)

### 專題小方向

- [模型推論與追蹤細則](.agents/skills/mrt-inference/SKILL.md)
- [播放與逐幀對齊細則](.agents/skills/mrt-playback/SKILL.md)
