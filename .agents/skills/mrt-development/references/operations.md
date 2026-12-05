# 操作與驗證

## 啟動環境

- 重建 Windows x64、CPython 3.10 CPU 開發環境使用[版本約束](../../../../backend/constraints-win-cpu-py310.txt)，安裝步驟見[操作手冊](../../../../docs/skills/mrt-development/references/operations.md)。

- 根目錄執行 [start.ps1](../../../../start.ps1)；`-Dev` 依[開發依賴](../../../../backend/requirements-dev.txt)準備 Starlette／httpx2 測試環境與 lint 工具，`-Port` 選埠。參數以腳本宣告為準。
- Python、安裝與工具共用 `backend/.venv`；既有環境沿用，不因升級依賴切換 Python。選特定版本時先用該解譯器建立環境。前端依賴放 `frontend/node_modules`。
- 直接啟動服務須用 `backend/.venv/Scripts/python.exe -I backend/server.py`；入口拒絕其他解譯器或未隔離啟動。這是服務的要求，測試／lint runner 不一律加 `-I`。
- Windows RTC 使用 Selector loop，依 [backend/server.py](../../../../backend/server.py)；隔離服務亦須在建立迴圈時選相同 factory，不能只改 Uvicorn 設定。改依賴時讀 [RTC 相容](rtc-compatibility.md)。
- 正常停止用原終端 Ctrl+C；必要時 [stop.ps1](../../../../stop.ps1) `-Port` 核對程序身分後停止。未用完的鏡頭輸入依 [保留條件](runtime-lifecycle.md#資料保存與清理) 保存。

## 產物與資料

| 路徑 | 修改／清理邊界 |
| --- | --- |
| `assets/frontend/dist` | Vite 生成；改 `frontend/src` 或 `assets/frontend` 原始資產，再 build |
| `assets/backend/sources` | 上傳檔與來源描述；由來源服務管理，不當作工具 cache 刪除 |
| `assets/backend/input-cache` | 鏡頭原始輸入；依 [消費／租用條件](runtime-lifecycle.md#資料保存與清理) 釋放 |

被 Git 忽略不代表可刪；dist 存在也不代表對應目前 source。改 manifest、切分支或改前端後，依差異重建相關產物並記錄命令結果，不一律重裝依賴。

## 開發檢查

從相關單檔回歸與改動檔 lint 開始；鏡頭探測例：

```powershell
backend/.venv/Scripts/python.exe -B -m unittest discover -s backend/tests -p test_camera_probe.py
backend/.venv/Scripts/python.exe -B -m ruff check backend/src/server/input/camera_probe.py backend/tests/test_camera_probe.py
```

其他後端修改換成對應 `test_*.py` pattern／檔案。`-B` 只避免此次驗證新增 pycache。前端修改用 `npm --prefix frontend run build`（含型別檢查）；停止腳本修改用 `.\tests\launchers\test-stop.ps1`（只用替身，不停真服務）。

跨域回歸或影響難以隔離時，再擴大後端範圍：

```powershell
backend/.venv/Scripts/python.exe -B -m unittest discover -s backend/tests
backend/.venv/Scripts/python.exe -B -m ruff check backend/server.py backend/src backend/tests nodes
```

驗證自訂節點才讀 [擴充驗證](node-extension-validation.md)；多來源／混合批次才讀 [批次驗證](batch-validation.md)。
