# 阶纸 · 手工折屏铰纸弯曲谱归档

青槐装裱室由 5 人修整地方戏服展的手工折屏。试条员把纸铰在一次循环中的八个测点抄进保全簿，装裱师手算左右片差异，再把台账交给藏品库。手抄记录偶尔左右错置，不能凭峰值发现反复折弯的局部异常，续修时还可能覆盖前一版卷宗。

用服务登记折屏版次、纸族和左右试条，固定采样轴后做力谱非负分解。装裱师独立审签，藏品库按目录编号读取失败复样或正式卷宗。

## 快速启动

```sh
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:18427/health
curl -fsS http://127.0.0.1:18427/openapi.json
docker compose exec -T backend python -m scripts.seed_demo
```

| 用户名 | 演示密码 | 角色 |
|---|---|---|
| admin | admin-wangxu-demo | 装裱审签，登记参考谱，接收工作室记录 |
| operator | operator-wangxu-demo | 登记折屏与试条，提交两片配对重建 |
| viewer | viewer-wangxu-demo | 藏品库查阅原始测次、重建与卷宗 |

`POST /auth/login` 接收 JSON 用户名和密码，业务 API 读取返回的 Bearer JWT。首次运行导入同版左、右试条与两纸族各 14 条参考谱，`SEED_DEMO=false` 用于关闭演示数据。管理员用 `POST /reference-bend-profiles` 添加其他实测参考。

## 一天的业务剧本

1. 9:00 试条员读取 `GET /screens` 的 `SCREEN-K17` 第 1 版。
2. 9:10 核对同版第 8 循环的 `K17-LEFT-08` 和 `K17-RIGHT-08`。
3. 9:30 用 `POST /screens/{edition_id}/studies` 提交成对试条，方向或循环不匹配时返回 409。
4. 9:40 在 `GET /bend-studies/{id}` 查看两基谱、权重、重建和 RMSE。
5. 10:00 局部残差过大的第 10 循环不能签发，装裱室将干净的成对第 8 循环写入 `ARCH-K17`。
6. 10:20 管理员发布卷宗。藏品库可以重读，而试条员只能开下一版再接收试条。

## 模型与目录

提交时锁定纸族参考样本清单，输出参考谱的 SHA-256。用至少 10 条、8 维的非负力谱训练 2 分量 NMF。固定随机种子 23，卷宗阈值为每一侧 RMSE 不超过 0.65，超过阈值保留原始数据和返回说明。试条与参考数据均为合成演示。

纸族与左右方向的约束位于 `backend/migrations/010_screen_editions.sql` 和 `backend/domain/schemas.py`。两级审签和版次冻结见 `backend/domain/dossiers.py` 与 `backend/domain/screen_registry.py`。业务接口位于 `backend/domain`，JWT、事务、审计和任务进程位于 `backend/core`。

Nginx 网关端口 18427，FastAPI 直连 19427，PostgreSQL 端口 17927，Redis 提供 worker 心跳。Python 3.11 开发时可安装 `backend/requirements.txt`，从 backend 目录运行 `uvicorn main:app`，并设置 `DATABASE_URL`、`JWT_SECRET`、`PROJECT_ID` 与 `REDIS_URL`。Compose 环境变量与示例口令见 `.env.example`。项目采用 MIT 许可证。

## 借展单与折数额度

几场巡展分开看都能借，折数加起来却可能伤铰。借展额度按「同根纸铰」管理，规则落在 `backend/domain/loans.py` 与 `backend/domain/hinge_capacity.py`：

1. **同一基谱估算**：同纸族（construction）参考谱固定训练同一组 2 分量 NMF 基谱；同一纸铰各折弯循环的试条经基谱重建后取峰力，按循环做线性退化拟合，求重建峰力跌破停折线（`fold_stop_lines`，管理员用 `PUT /fold-stop-lines` 配置）的循环，向下取整为该铰可承受的总折数。退化斜率非负、试条不足两个循环、停折线缺失或没有成功重建时均判定估不出，只能缓借。
2. **两侧都够才接单**：`POST /loan-orders` 对左右两侧分别估算，扣掉已折（settle）与已预留（reserve）后，两侧余量都不小于计划折数才接单（reserved）并双侧预留；任一侧估不出或余量不足即缓借（deferred），不扣任何额度。同一标的用 `pg_advisory_xact_lock` 串行化，两单同时提交也不会透支。
3. **幂等与重试**：建单与归还都要求幂等键；同键重试返回首次结果（HTTP 200）且不重复扣，键跨借展单/标的复用返回 409。缓借单可用 `POST /loan-orders/{id}/retry` 按当前余量重新评估。
4. **出库与归还**：`POST /loan-orders/{id}/dispatch` 出库；归还 `POST /loan-orders/{id}/returns` 按实折数结算——释放原预留、改记实际折数，超出计划也照记并在 `decision_note` 标注。可分侧归还，两侧齐了才置为 returned，同一侧不可重复结算。
5. **返库换一侧**：`POST /accessions/{accession}/hinges/{side}/switch` 开新版次承接同一 accession；已折台账永久留在旧铰，待借单（reserved/deferred）连同预留转到新铰并按新铰余量逐单重评。新铰尚无实测重建时，沿用旧铰同基谱估算的容量上限（`hinge_capacity_snapshots`，已折从 0 起算）；新铰完成自己的重建后快照自动失效。
6. **查询依据**：`GET /accessions/{accession}/loan-capacity` 返回两侧的估算过程（峰力序列、斜率、截距、停折点、总折数）与扣还台账（已折、预留、可用余量）；`GET /loan-orders/{id}` 返回单据、台账流水与归还记录。

测试：`SEED_DEMO=false python -m pytest backend/tests`（需要可达的 PostgreSQL 与 Redis，用例自带 LOANT 前缀数据清理）。
