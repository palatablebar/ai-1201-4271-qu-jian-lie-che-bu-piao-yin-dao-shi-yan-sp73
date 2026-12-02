# 规则和回归索引

## 功能模块

| 模块 | 使用者动作 | 入口 | 核心文件 | 回归测试 |
|---|---|---|---|---|
| M1 ticket_intents | 组合词条按业务域和有效期解析，再沿别名展开。 | `ticket_intents.service` | `src/railentry/ticket_intents/rewrite.py` `src/railentry/ticket_intents/contracts.py` | `tests/test_ticket_intents.py` |
| M2 entry_routes | 维护倒排索引，并把业务域的独立召回与词语召回做秩融合。 | `entry_routes.service` | `src/railentry/entry_routes/retrieval.py` `src/railentry/entry_routes/contracts.py` | `tests/test_entry_routes.py` |
| M3 journey_eligibility | 卧铺或改签渠道无权参与指定补票入口 | `journey_eligibility.service` | `src/railentry/journey_eligibility/decisions.py` `src/railentry/journey_eligibility/contracts.py` | `tests/test_journey_eligibility.py` |
| M4 rail_experiment | 按行程与操作者稳定分配补票实验组 | `rail_experiment.service` | `src/railentry/rail_experiment/decisions.py` `src/railentry/rail_experiment/contracts.py` | `tests/test_rail_experiment.py` |
| M5 ticket_namespace | 同一补票会话只能占一个互斥实验位 | `ticket_namespace.service` | `src/railentry/ticket_namespace/decisions.py` `src/railentry/ticket_namespace/contracts.py` | `tests/test_ticket_namespace.py` |
| M6 entry_reliability | 按真实补票回执滚动切回人工补票 | `entry_reliability.service` | `src/railentry/entry_reliability/decisions.py` `src/railentry/entry_reliability/contracts.py` | `tests/test_entry_reliability.py` |
| M7 ticket_entry | 按交付门槛生成业务动作，附参考数据和诊断。 | `ticket_entry.service` | `src/railentry/ticket_entry/publication.py` `src/railentry/ticket_entry/contracts.py` | `tests/test_ticket_entry.py` |

## 边界回归

| 编号 | 业务边界 | 处理位置 | 测试 |
|---|---|---|---|
| TRAP-54 | 更新词条后下一次检索使用新展开。 | `src/railentry/ticket_intents/rewrite.py` | `tests/test_ticket_intents.py::TestBusinessRules::test_replacement_drops_previous_expansion` |
| TRAP-50 | 两个召回通道用名次合并，重复候选未重复占位。 | `src/railentry/entry_routes/retrieval.py` | `tests/test_entry_routes.py::TestBusinessRules::test_reciprocal_ranking` |
| TRAP-42 | 未来版本及撤回记录被排除。 | `src/railentry/entry_routes/retrieval.py` | `tests/test_entry_routes.py::TestBusinessRules::test_visibility_clock` |
| TRAP-43 | 没有可交付候选时给出空动作和原因。 | `src/railentry/ticket_entry/publication.py` | `tests/test_ticket_entry.py::TestBusinessRules::test_empty_decision` |
| TRAP-53 | 同条业务记录重放时其他写请求不会改写结果；重排在预期版本中确定。 | `src/railentry/desk.py` | `tests/test_release_lifecycle.py::TestReleaseLifecycle::test_request_does_not_inherit_previous_candidates` |
| TRAP-26 | 两个调用方不能用同一旧版本各自推进发布。 | `src/railentry/desk.py` | `tests/test_release_lifecycle.py::TestReleaseLifecycle::test_stale_revision_does_not_publish` |
| TRAP-14 | 同一批内重复业务键被一并隔离。 | `src/railentry/ticket_intents/service.py` | `tests/test_ticket_intents.py::TestBusinessRules::test_reject_duplicate_references` |
| TRAP-61 | 本站与通用释义分通道召回；本站有存活入口时通用独占入口不下发，本站召回全部失去资格后才放行通用入口。 | `src/railentry/entry_routes/retrieval.py` `src/railentry/ticket_entry/publication.py` | `tests/test_entry_routes.py::TestBusinessRules::test_station_and_global_glossaries_feed_separate_lanes` `tests/test_ticket_entry.py::TestBusinessRules::test_station_recall_withholds_global_only_entrances` `tests/test_ticket_entry.py::TestBusinessRules::test_global_entrances_open_when_station_recall_loses_eligibility` |
| TRAP-62 | 原文精确命中的入口锚定本站通道，通用词条换版不会摘除或重排它。 | `src/railentry/entry_routes/retrieval.py` | `tests/test_entry_routes.py::TestBusinessRules::test_exact_label_hit_is_anchored_to_station_lane` `tests/test_entry_routes.py::TestBusinessRules::test_global_glossary_reissue_does_not_drop_exact_hit` |
| TRAP-63 | 撤回入口在任何召回通道（含通用兜底）都不放行。 | `src/railentry/entry_routes/retrieval.py` `src/railentry/ticket_entry/publication.py` | `tests/test_entry_routes.py::TestBusinessRules::test_withdrawn_entrance_is_never_recalled` `tests/test_ticket_entry.py::TestBusinessRules::test_global_fallback_never_revives_withdrawn_entrance` |
