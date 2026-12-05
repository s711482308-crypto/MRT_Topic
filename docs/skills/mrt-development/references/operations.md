# 操作與驗證

本頁維護啟停、工作台操作與開發命令。模組責任見 [架構邊界](architecture.md)，工作及資料保留見 [生命週期](runtime-lifecycle.md)，節點擴充見 [SDK](node-sdk.md)。

## 啟動環境

從專案根目錄執行 `start.ps1`。它會檢查同一個 `backend/.venv`、Python 依賴與前端建置；`-Dev` 安裝並檢查開發工具，`-Port` 指定服務連接埠。完整參數以 [start.ps1](../../../../start.ps1) 為準。

Python 安裝、工具與服務使用同一個 `backend/.venv`。`start.ps1` 沿用既有環境，僅在環境不存在時透過 PATH 中的 `python` 建立；首次選用特定 Python 版本時，先以所需解譯器建立此環境，再執行啟動。升級套件不會自動切換 Python。前端依賴留在 `frontend/node_modules`，不做全域安裝。

要重建已驗證的 Windows x64、CPython 3.10 CPU 開發環境，在新工作目錄使用新的虛擬環境，套用[依賴版本約束](../../../../backend/constraints-win-cpu-py310.txt)。先從 PyTorch CPU 索引安裝兩個 CPU wheel，再安裝其餘開發依賴。

```powershell
py -3.10 -m venv backend/.venv
$projectPython = '.\backend\.venv\Scripts\python.exe'
$cpuConstraints = '.\backend\constraints-win-cpu-py310.txt'
& $projectPython -I -m pip --isolated --require-virtualenv install --no-deps -c $cpuConstraints torch torchvision --index-url https://download.pytorch.org/whl/cpu
& $projectPython -I -m pip --isolated --require-virtualenv install -c $cpuConstraints -r backend/requirements-dev.txt
& $projectPython -I -m pip check
.\start.ps1 -Dev
```

其他 Python 版本與硬體沿用一般啟動流程。更新 CPU 基準時，在新的環境安裝並重新驗證後再一起更新版本約束。

若不用啟動腳本而直接執行服務，必須使用專案虛擬環境並啟用 Python 隔離模式：

```powershell
backend/.venv/Scripts/python.exe -I backend/server.py
```

服務入口會先拒絕其他解譯器、未隔離啟動或外部 site-packages，這類環境拒絕不應被誤認為功能回歸。`-I` 是服務啟動契約，不要求測試與 lint runner 一律套用；下方驗證命令沿用自己的載入方式。

Python 與 aioice 的版本選擇及回補限制見 [RTC 相容與交易回歸](rtc-compatibility.md#python-與依賴選擇)。

Windows 啟動入口為 RTC 使用 Selector 事件迴圈，避免 UDP 傳送中關閉時永久等待；實際 Uvicorn loop 設定由 [backend/server.py](../../../../backend/server.py) 維護。另開隔離服務時沿用此設定；若已自行建立迴圈再呼叫 `Server.serve()`，須在建立迴圈時選用相同 factory，不能只修改 Uvicorn 設定。

正常停止在原服務終端按 Ctrl+C；必要時以 [stop.ps1](../../../../stop.ps1) 的 `-Port` 選取連接埠，核對程序身分後停止。鏡頭原始輸入的保留與釋放規則見生命週期。

## 生成產物與執行資料

| 路徑 | 用途與修改方式 |
| --- | --- |
| `assets/frontend/dist` | Vite 產生的前端資產，建置時清理並重建；修改 `frontend/src` 或 `assets/frontend` 的原始樣式、語系與主題，再執行 build，不直接修補輸出檔 |
| `assets/backend/sources` | 使用者上傳影片與來源描述，由來源服務管理；即使被 Git 忽略，也不能當作一般工具 cache 刪除 |
| `assets/backend/input-cache` | 已擷取的鏡頭原始片段與時間索引；只有已分析、所有播放讀取者用完且 decoder 釋放後才可清除，取消時未用完的輸入仍保留 |

生成檔存在不代表對應目前原始碼。切換分支、修改前端來源或依賴 manifest 後，依差異更新受影響的依賴／產物，再用該版本驗證；不為每次工作自動重裝全部依賴。記錄實際執行的命令及結果，避免以舊 dist 通過當前修改的驗收。詳細資料保留規則仍見 [生命週期](runtime-lifecycle.md#資料保存與清理)。

## 工作台操作

1. 在「監看」上傳影片或新增已授權的鏡頭來源；鏡頭連接檢查成功後才加入列表，失敗原因直接顯示。
2. 在「流程節點」搜尋節點，點選或拖放新增；點選或拖曳具名接點連線。
3. 模型節點選擇權重及部署資源，再將其 model 接點接到邏輯節點；邏輯節點編輯偵測、裁切或時序策略。上傳資源成功後仍需套用設定。
4. 完成有效的 `FrameAnalysis` 路徑後套用，回到「監看」勾選來源並按「開始分析」。執行中可編輯草稿，待工作結束後套用。

畫布空白處可拖曳平移，滾輪縮放；點選畫布後才啟用畫布快捷鍵，節點清單與設定面板保留各自操作。「更多 → 快捷鍵說明」提供完整命令。

節點套件或語言表變更後，以「更多 → 重新載入節點」取得新目錄。server 核心或 SDK 程式變更需重啟後端；自訂節點的完整驗收與還原見 [擴充驗證](node-extension-validation.md)。

## 勾選來源與停止

勾選一個或多個來源後，按「開始分析」啟動整批來源。影片與鏡頭可同批分析，點選來源列切換監看。來源時鐘及跨來源關聯範圍見生命週期。

啟動分析後持續消費播放，避免正常背壓使工作停等。「停止全部分析」取消本批所有來源的分析及播放並停止鏡頭擷取，不等待鏡頭積壓尾段；等待執行中的單次操作及必要清理完成後結束。未用完的原始鏡頭輸入依生命週期契約保留。

分析與播放模式取自流程設定。選用完整逐幀分析與自動慢播時，播放速度會隨可持續供應速度調整，減少片段邊界等待；這不代表推論已達到即時速度。模式與相容設定見生命週期。

監看顯示的播放 FPS 反映畫面實際呈現速率，分析 FPS 反映後端處理速率；有有效播放量測時另顯示自動播放倍率。停止、緩衝或尚無可量測資料時，播放 FPS 顯示「—」。

## 開發檢查

超過四來源或影片／鏡頭混合的完整整合驗證見 [批次驗證流程](batch-validation.md)。

API 測試使用 Starlette 的 `TestClient` 搭配 `httpx2`。以 `start.ps1 -Dev` 安裝[開發依賴](../../../../backend/requirements-dev.txt)，其中列出支援的測試版本。先選與修改相關的單檔測試，再對改動的 Python 原始碼及測試檔執行 lint。例如只調整鏡頭探測時：

```powershell
backend/.venv/Scripts/python.exe -B -m unittest discover -s backend/tests -p test_camera_probe.py
backend/.venv/Scripts/python.exe -B -m ruff check backend/src/server/input/camera_probe.py backend/tests/test_camera_probe.py
```

其他後端工作將 pattern 換成對應的 `test_*.py`，有多個受影響模組時加入各自回歸。`-B` 只用來避免此次驗證產生 Python bytecode cache，不是產品行為要求。單檔探測測試使用可控 capture／子程序替身，通過不代表實體攝影機與網路已驗證。

| 修改範圍 | 必要檢查入口 |
| --- | --- |
| 前端原始碼、樣式或資產 | `npm --prefix frontend run build`，包含型別檢查與 Vite 產物；交互流程另依 [前端指引](frontend.md) 確認 |
| 停止腳本或程序歸屬規則 | `.\tests\launchers\test-stop.ps1`；使用程序與網路替身，不停止真實服務 |
| 純文件 | 核對內容對應的實作、命令及本地連結；文件改動本身不要求所有媒體整合案例 |

跨模組契約、共享 SDK 或生命週期的影響難以隔離，或需要整體後端回歸時，擴大為：

```powershell
backend/.venv/Scripts/python.exe -B -m unittest discover -s backend/tests
backend/.venv/Scripts/python.exe -B -m ruff check backend/server.py backend/src backend/tests nodes
```

全套檢查通過後，只有新改動、失敗或未解問題才需要重跑／擴大；相關測試方法由各領域指引維護，資料保存邊界仍依生命週期。
