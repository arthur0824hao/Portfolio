# Nerve 架構

Nerve 是 BH 的工具目錄。每一條「神經」是一項能力（例如一支指令、一個檢查），目錄記下它從哪份原始碼整理出來、依賴哪些其他能力。代理開工時讀的工具索引就是從這裡產生的。原始碼在 [../src/](../src/)。

標「未公開」的檔，這次沒有放進公開庫：多數是公開前的掃描規則命中（例如變數名稱長得像密碼），寧可先不放，設計仍寫在這裡。

## 為什麼要有它

代理只會用它知道的工具。工具散在幾百支腳本裡，代理看不到，就會自己重寫一支，或用錯舊版。實際量過一次：每個 session 載入的工具索引列了 78 條，真正存在的有 313 條（見 [nerve-index-regen.py](../src/nerve-index-regen.py) 的說明）。索引改成從原始碼重算之後，兩邊才對得起來。

## 組成

```mermaid
flowchart TD
    SRC["各腳本原始碼"] --> V1["V1：盤點<br/>找出所有能力"]
    V1 --> V3["V3：算出單一註冊表與依賴圖"]
    REG["註冊表<br/>新增時加鎖"] --> V3
    V3 --> LINT["依賴檢查<br/>查不到來源就失敗"]
    V3 --> IDX["產生 session 載入的索引"]
    V3 --> REP["使用紀錄回報"]
```

| 部分 | 檔案 | 職責 |
|---|---|---|
| 盤點與依賴圖 | [nerve-layer-compute.py](../src/nerve-layer-compute.py) | V1 從原始碼盤點，V3 算出單一註冊表和依賴圖。 |
| 依賴檢查 | [nerve-manifest-lint.py](../src/nerve-manifest-lint.py) | 每條依賴都要能對到原始碼裡實際看到的呼叫；對不到就判失敗，不猜。 |
| 新增登記 | [nerve-registry-add.py](../src/nerve-registry-add.py) | 加檔案鎖、自動處理引號，多個代理同時登記也不會把註冊表寫壞。 |
| 索引產生 | [nerve-index-regen.py](../src/nerve-index-regen.py) | 從註冊表重算每個 session 載入的工具索引。 |
| 使用回報 | [nerve-report.py](../src/nerve-report.py) | 記錄誰用了哪條神經，做帳。 |
| 指令閘門 | [opencode-bh-nerve-gate.py](../src/opencode-bh-nerve-gate.py) | 代理要執行的 shell 指令先經過這裡，不在允許範圍內的擋下。 |
| 動態組合（原型） | [dynamic-nerve-engine.py](../src/dynamic-nerve-engine.py) | 試驗中：把幾條神經組成有型別、有身分檢查的流程。預設不啟用。 |
| 啟動器 | `ool-l1.py`（未公開） | 綁定世代的啟動器，附完成偵測。 |
| 名詞表 | [bh-glossary-propose.py](../src/bh-glossary-propose.py)、[bh-glossary-obsidian.py](../src/bh-glossary-obsidian.py)、[glossary-ssot-crosswalk.py](../src/glossary-ssot-crosswalk.py) | 名詞提案、筆記庫顯示，以及比對兩份名詞表有沒有分歧。 |

## 設計原則

- **單一註冊表**：工具目錄只有一份，索引、檢查、報表都從它算出，不各自維護清單。
- **依賴要有出處**：寫在文件裡的依賴不算，要在原始碼裡看得到呼叫才算。這樣改名或刪檔時，依賴圖會跟著反映，而不是留下一堆斷掉的連結。
- **寫入加鎖**：註冊表是多個代理共用的檔案，所有寫入都經過同一支加鎖的程式。

[回 Nerve 說明](../README.md)
