# board-cards｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：PO-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [card-lint.py](./src/card-lint.py) | 867 | card-lint — Human 卡寫完後的機器檢查（PO-Heron r1523，2026-11-24）。 |
| src | [card-render-probe.py](./src/card-render-probe.py) | 43 | 卡片 meta-bind 實際渲染探測（PO-Heron r1541；Arthur 11-25 09:29 WB「drift: 這個metabbind寫法會導致異常顯示」）。 |
| src | [hot-mover.py](./src/hot-mover.py) | 636 | hot 卡隨欄位自動進出（Arthur 2026-11-21 21:41 WB「標了processed可以自動移出hot嗎」）。 |
| src | [review-queue.py](./src/review-queue.py) | 91 | 待審帳（PO-Heron r1662）。Arthur 2026-12-03 G-side 暫停期間卡上：「全部標待審即可  要有機制讓G知道要審哪些」。 |
| src | [teach-answer-merge.py](./src/teach-answer-merge.py) | 24 | Merge Meta Bind answers between the two copies of a fill-in doc (non-empty wins; both set -> newer file wins). |
| docs | [SCRUMBAN.json](./docs/SCRUMBAN.json) | 46 | "columns": [ |
| docs | [HUMAN-SURFACE-LANGUAGE.json](./docs/HUMAN-SURFACE-LANGUAGE.json) | 61 | "adoption": "ARTHUR_APPROVED", |
| docs | [WB-DEMO-CARDS.json](./docs/WB-DEMO-CARDS.json) | 73 | "approval_id": "ARTHUR-ACP-2026-10-01-PO-HERON-R16-G12-G13-G14", |
