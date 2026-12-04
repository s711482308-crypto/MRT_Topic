# RTC 相容與 STUN 交易回歸

本頁維護 aioice 相容處理的原因、版本範圍及交易回歸方法。安裝與事件迴圈依 [操作指引](operations.md#啟動環境)，批次停止、跨分頁及控制斷線恢復的整合流程統一見 [批次驗證](batch-validation.md)。

## Python 與依賴選擇

專案 Python 支援範圍由 [pyproject.toml](../../../../pyproject.toml) 宣告，aioice 的版本選擇由 [requirements.txt](../../../../backend/requirements.txt) 的 environment markers 宣告。

| Python | 相容路徑 |
| --- | --- |
| 3.10 | 使用固定的 aioice 0.10.2，由 MRT 補上交易完成檢查 |
| 3.11 以上 | 使用 aioice 0.11 起的官方已修正版；實際上下限以 requirements 為準 |

[aioice 0.11 的發行資料](https://pypi.org/project/aioice/0.11.0/) 要求 Python 3.11 以上，因此不能只提高 aioice 最低版本而破壞專案既有的 Python 3.10 支援。Windows 的 UDP 關閉與事件迴圈選擇另依操作指引；它與下述 STUN 回呼競態是兩個不同問題。

## 修正與責任邊界

交易成功、收到錯誤回覆或被取消時，Future 可能已完成，但 `Transaction.run()` 的 `finally` 尚未取消同輪已到期的 retry。此時繼續重送會發出多餘封包，耗盡重試後再次完成 Future 則可能產生 `InvalidStateError`。問題在到期 retry，不是單純重複收到 response。

[aioice_compat.py](../../../../backend/src/server/media/aioice_compat.py) 回補 [官方 0.11 的完成檢查](https://raw.githubusercontent.com/aiortc/aioice/0.11.0/src/aioice/stun.py)：Future 已完成就結束回呼；尚未完成則委派原 retry，保留重試次數、退避及正常逾時。

- [PeerManager](../../../../backend/src/server/media/peers.py) 建構時安裝，早於任何 peer、STUN 交易或 retry 排程；匯入模組本身不安裝。已排程的舊 bound callback 不會因事後替換方法而更新，不能用執行中的熱補丁取代正常啟動。
- Runtime guard 僅依實際安裝的 aioice 版本判斷，只處理精確的 `0.10.2`，不另依 Python 分支；重複建立 manager 不重複包裝。其他版本不查找或修改私有交易方法。
- 私有方法接觸集中在此相容模組；不修改 `.venv` 檔案、不複製交易演算法，也不由 client、節點或事件迴圈例外處理器吞掉錯誤。
- Peer、decoder 及來源租用仍走原清理流程；已取得租用但尚未建成 track 的部分初始化也須關閉 peer、釋放租用。交易完成檢查不代表可提早釋放資源。契約見 [生命週期](runtime-lifecycle.md)。

## 交易回歸與升級

修改此相容層或 RTC 依賴時，依操作指引的測試命令執行 [STUN 交易測試](../../../../backend/tests/test_stun_transactions.py) 及 [peer 生命週期測試](../../../../backend/tests/test_media_peers.py)。核對：

1. 正式 `StunProtocol.request()` 與真正的 TimerHandle，在同輪 ready queue 中先完成／取消 Future、再執行到期 retry；同時涵蓋仍可重送及耗盡重試的預算。以可控排程重現，不靠 wall-clock sleep 或 CPU 負載猜時序。
2. 成功、錯誤回覆及取消後沒有額外發送或回呼例外；正常未完成交易仍依原退避重試，最後回報 `TransactionTimeout`，遲到回覆不能改寫終態。
3. 交易表清空、原 timer 取消，解除 observer 引用及 GC 後交易物件可回收；重複初始化維持同一 guard，排除的版本不碰私有介面。錯誤觀測仍委派既有 handler，不過濾日誌。

需要負向對照時，只在獨立測試程序的記憶體暫時恢復未修方法，確認相同案例能揭露例外或多餘發送；不可改動執行中服務或安裝檔案。完成後再依批次驗證檢查真實連線與收尾。

將來移除此回補前，先確認所有受支援 Python 都能安裝官方已修正版，同步核對專案 Python 宣告、移除或更新 requirements 舊版本分支，再移除相容模組與 PeerManager 掛接。保留對官方版本仍有效的交易及資源回歸，不把版本升級本身當作驗證完成。
