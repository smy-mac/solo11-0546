# 零号环实验台

Python 3.11+ 标准库和 SQLite 即可运行。每拍是 1 秒，轨道、射频和真空采用固定尺寸的合成教学模型。所有判定用 `Fraction`，参数不对应真实设施。

## 从空库运行

```sh
d=$(mktemp -d)
python3 -B -m ringlab init --db "$d/ring.sqlite"
python3 -B -m ringlab orbit --db "$d/ring.sqlite" --input '{"type":"create","scene_id":"manual","event_id":"new","expected_revision":null,"ticks":1,"P0":0,"config":{"orbit":{"segments":[{"A":[[1,0],[0,1]],"b":[2,0]},{"A":[["1/2",0],[0,"1/2"]],"b":[0,0]}],"h":[1,1,1],"g":1,"jmin":-2,"jmax":2}}}'
python3 -B -m ringlab orbit --db "$d/ring.sqlite" --input '{"type":"tick","scene_id":"manual","event_id":"t0","expected_revision":0,"tick":0,"inputs":{}}'
python3 -B -m ringlab demo --db "$d/ring.sqlite" > "$d/demo.json"
python3 -B -m ringlab report --db "$d/ring.sqlite" --scene joint-limit
python3 -B -m ringlab audit --db "$d/ring.sqlite" --scene joint-interrupt
python3 -B -m unittest discover -s tests -v
```

命令 `orbit`、`rf`、`vacuum`、`step` 分别办理磁轨、射频、真空和联合场景的创建与推进。`configure` 单独办理换代。`--input` 可接收 JSON、`@文件名` 或 `-`（标准输入）。[夹具文件](ringlab/fixtures.json) 含各模式可提交的完整事件。`demo` 用固定 ID 逐一提交这些事件，并从数据库生成报告，可在同一个库中重复运行。`report` 展示前沿、配置时间线、逐拍输入和子账及汇总。`audit` 对原库只读，并在临时库重放已提交事件，发现偏差时返回实体与拍号。退出码 `0` 表示成功，`2` 表示请求拒绝或审计偏差，`3` 表示存储或内部结算故障。物理拒注、闭轨奇异和失捕是正常办理的业务结果。

## 输入字段

所有事件含 `type`、`scene_id`、`event_id`、`expected_revision`。ID 接受 1–64 个 ASCII 字母、数字、下划线或连字符。修订和拍号是 JSON 整数。

| `type` | 附加字段 |
| --- | --- |
| `create` | `ticks`（1–256）、`P0`（非负，PU）、`config`。预期修订用 `null`，创建后实际修订为 0。|
| `tick` | `tick`（从 0 开始）、`inputs`（见下表）。|
| `configure` | `tick`（当前下一拍）、`config`（完整配置）。每个边界只接受一次换代。|

| 模式 | `config` 的键 | `inputs` 的键 |
| --- | --- | --- |
| `orbit` | `orbit` | 空对象 |
| `rf` | `rf` | `F`、`delta`、`I`，仅 `I>0` 时须同时给 `p`、`e` |
| `vacuum` | `vacuum` | `Q`、`s`、`I`、`keep_ok`、`inject_ok`，后两项是合成布尔见证 |
| `step` | `orbit`、`rf`、`vacuum` | `F`、`delta`、`Q`、`s`、`I`，仅 `I>0` 时须同时给 `p`、`e` |

逐拍量不继承。有理输入用 JSON 整数或字符串 `分子/正分母`，原始分子绝对值及分母至多 1000。禁止浮点、重复键和未声明字段。`F`（教学焦耳）、`Q`（PU）和 `I`（BU）非负，`s` 是 `[0,1]` 抽除份额，`delta` 是有符号失谐格，`p` 是 `[-2,2]` 相位格，`e` 是教学能偏 EU。输出用最简分数，分母为 1 时用 JSON 整数。

- `orbit` 含 `segments`（恰好两段，依序各有无量纲 `A` 和毫米偏置 `b`）、`h`（三站正半宽，毫米）、`g`（正步长，毫米/格）、`jmin`、`jmax`（`[-16,16]` 中的整数闭区间端点）。依序应用两段仿射变换，校正在第一段末端叠加。以 `abs(x0)`、`abs(j)`、`j` 依次排序，参考和实际选格分别使用完整格区间和允许区间。余量等于零时通行。
- `rf` 含正数 `g_rf`（EU/(焦耳·相位格)）、`D`（EU/相位格）、`B`（无量纲阈值），及非负 `L`（EU/拍）。腔能量独立分为反射 `R` 与耦合 `T`。`V>0` 时计算 `p_star=L/V`，用 `k=V/D` 及桶阈值判稳定和捕获。捕获前后精确校验 `J`。新旧入口坐标必须相同才能合团。
- `vacuum` 含非负 `c`（PU⁻¹）、`alpha`（焦耳/BU）、`beta`（PU/焦耳）、`Pmax`（PU）。第一拍读按初压裁定的门闩，换代后本拍继续使用此前结算的门闩。联合拍先算闭轨和 RF，依门闩、闭轨、RF、合团的顺序判注入。即时热 `alpha*(Dloss+U)` 与上拍待热 `Z` 一起放气，先抽除，再用 `min(1,c*P_after)` 散射。散射生成的热留到下一拍。`P_after<=Pmax` 时次拍开放。散射份额为零时寿命为 `null`，状态为 `INFINITE`。

新配置和拍各增加一次修订，只有拍推进时钟。前沿、子账、输入和回执一起提交。相同事件 ID 和规范载荷重试时返回原回执，完成后的场景也可重试。同 ID 改载荷返回 `EVENT_CONFLICT`。新事件必须提交到当前修订和下一拍。配置换代保留先前存量、压力、待热、门闩和历史拍。报告中的 `config_revision` 可定位每拍生效的参数。

## 联合演练

以下是由本地命令复算的精确结果。运行时报告只读取已提交的事实。

| 场景 | 拍 | 复算结果 |
| --- | --- | --- |
| `joint-normal` | 0 | 选格 −2，三站横向位置均为 0。`(R,T,V,p*)=(0,2,1,1/2)`，桶阈值上界 `3/16`。`N'=4, P'=0, S=0`，寿命无限。 |
| `joint-limit` | 0 | 参考格 −2，实选 −1，横向坐标 `1,2,1`，余量 `0,−1,0`。`U=4, H=4, P'=1`，次拍 `HOLD`。 |
| | 1 | 放宽校正区间，旧修订被拒。按新修订提交后通行，`P'=1/2`，次拍 `OPEN`。 |
| | 2 | `P'=1/4, S=1/4, N'=15/4`。 |
| `joint-detune` | 0 | `J=1/16`，出口 `(1/2,1/4)`，`N'=2, P'=0`。 |
| | 1 | `(R,T,V,p*)=(1,1,1/2,1)`，`NO_BUCKET`，`Dloss=2, H=2, P'=1/2`，次拍 `OPEN`。 |
| | 2 | `P'=1/4, S=1/8, N'=15/8`。 |
| `joint-interrupt` | 0 | `P'=2, S=2, N'=2, Z'=2, τ=2` 秒，次拍 `HOLD`。 |
| | 1 | `H=2, P'=3/2, S=3/4, N'=5/4, Z'=3/4, τ=8/3` 秒。 |
| | 2 | 中断后仍待办拍 2，前沿保留拍 1 的压力、束量、待热与门闩。重试后 `H=3/4, E=15/8, P'=0, N'=5/4, Z'=0`，门闩 `OPEN`，场景完结。 |
