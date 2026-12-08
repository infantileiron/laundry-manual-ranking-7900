# 晨芦洗衣房·洗涤设备手册问答

晨芦团洗中心按直营网点和操作人权限检索日常交接手册，保留可对照的原文出处。

## 本地运行

运行环境为 Python 3.11.2。只使用标准库，SQLite 以 WAL 模式保存状态。

```sh
python3 -m app seed
python3 -m app demo
python3 -m app deltas --limit 4
python3 -m app --actor demo-viewer --role viewer search examples/query.json
python3 -m app --actor demo-viewer --role viewer search examples/dirty-query.json
python3 -m app operate examples/operation.json --key sample-operation
python3 -m unittest
```

正常样例首条结果为 `CL-H-LINT`。异常样例结果为空或需澄清。

## 两百条长交接问题发布前预演

`python3 -m app rehearse` 会按题述形态确定性生成滨河、塔东两店各 2000 册（共 4000 页，同故障模板页互为近似、按页号排序）与 200 条带设备编号的整段交接描述，然后走真实链路：草稿导入 → 暂存策略 → `preview` 200 条样例（发布前预演）→ `require_match` 严格发布 → 200 次 `search` 连续查询。报告输出每条批次的命中数与耗时，全部首条引用为描述对应原页且预演批 ≤20 秒时退出码为 0，否则为 3。

```sh
python3 -m app rehearse                      # 全规模 4000 页 / 200 问，临时库
python3 -m app rehearse --questions 20 --manuals-per-store 200
python3 -m app rehearse --rehearse-db data/rehearsal.sqlite3
```

检索对长描述中的设备编号做了独立的、不被共享故障词面稀释的精确编号通道（见 `app/domain/index.py`）：编号在记录 id、`device_no` 类字段或正文任一位置出现均可认回；同模板近似页不再因得分持平、按页号排序而抢走第一条。

换版原子性与并发一致性由发布事务和每查询快照保证：发布在单个 SQLite 事务内写入新版本与索引并翻转 `live` 指针，中途失败整体回滚、旧版仍可查；查询在同一读事务内读取一个 generation 的校验快照，回答中的全部引用只可能来自同一版手册（回归见 `tests/test_rehearsal.py`、`tests/test_version_consistency.py`）。

## 业务流程

- 07:30 店长清点滨河、塔东两店的日常操作说明和当前印发页。
- 08:00 领班用本人账号查本店洗涤剂补领卡和绒屑盒登记页。
- 08:15 接续上一问时，系统复核同一操作人、会话序号和可访问的手册快照。
- 08:25 原样引用匹配句并标出章节和页码；无足够证据时建议现场核对。
- 09:00 收回旧交接页，当前快照立即使旧会话承接标识失效。
- 10:00 复核新印发页，在变化记录中记录网点并重新提问。

## HTTP 服务

设置三个不同的 CATALOG_*_TOKEN 后运行 `python3 -m app serve --seed`。使用 Docker 时，也可运行 `docker compose up --build`。默认绑定同机的 8000 端口。

可用接口见 [HTTP 字段](docs/http.md)，上线与回滚规则见 [变更发布](docs/releases.md)。
