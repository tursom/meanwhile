# 夜班站实验手册（主持人，含谜底）

> 本文与同目录 `package.yaml` 属于旧引擎。v2 请用 [story.nightbus 主持台](../../examples/orthogonal/v2.md#劳驾开一下门)，仅实现本团教具的标定范围。以下旧动作和命令不适用于 v2。

模型在 [package.yaml](package.yaml) 的 `nightbus.World.rewrites.transforms`，开局后按本档冻结版本执行。无需联网、导入脚本或查询原文。`nightbus.Measurements` 为主持人提供运行时参数表。通用接口见 [本地数值计算](../../engine/TRANSFORMS.md#本地数值计算)。

## 观测协议

1. 区分本人观察、纸面预测、世界状态。装置的配置与位置来自本线，不能从玩家期望的答案反推输入。将实际操作者、操作对象和测量条件送入 `actions`，用 `graph preview --brief` 读 `outcomes[].captured` 和 `effects`。参数见清单；`world.Scalar` 用最多 12 位小数的十进制字符串，计数和序数用整数。
2. `Pulse`、`ClockRun`、`Expose` 需要现场角色和对应房间组件。其他动作是条件计算器，不授予现场访问权，不代表已发射、碰撞或有接收人。即使模型算出了未来到达时刻，也只在该观测真正发生时交付。变轨、遮挡、换钟等改变边界条件的动作需重新计算。查询、预测不能当作测量。
3. 多段运动在各段独立计算，加入等待时间。交会分别核对两边的可达范围和固有时。测量结论按实写回物件或个人记录，不把预演输出当作全员知识。`graph outcomes --ref character:passenger` 可追查本分支祖先节点的输入和结果。

Studio 助手的完整生成先按 `context.measurements` 选择本轮动作与时间，预演后把这些动作的回执交给模型，补全正文和状态后再核对回执。带现成动作的草稿沿用其条件；只补正文不追加动作。模型负责场景判断与文字表达，复验比较的是动作及结果，不是自然语言的真伪。

例如，距两窄带光源 12 格处的接收器以速度 1 匀速远离。取波长 1.25、1.5 分别用 `Intercept`：前者在站钟第 36 刻追上，后者 `arrives=0`，此时 `position`、`delay`、`proper` 的 −1 仅代表无交点。到站钟第 40 刻，若现场能查阅同步记录，能确认的是只记录到一次信号。若只看到远处指示灯，还须另算灯到眼睛的传播，不能把接收器读数直接当目击事实。

## 公式与来源

以下为根据 Greg Egan 的 [物理笔记](https://www.gregegan.net/ORTHOGONAL/ORTHOGONAL.html#CC) 实现的特定模型。取时间与长度同尺度，`νmax=h=kB=1`（所以 `ℏ=1/(2π)`），电荷用有理化单位，引力取 `G=1`。站内仪器可有不同标尺，不把刻度直接换成游戏分钟。

| 依据 | 可计算的量与假设 |
| --- | --- |
| [运动几何](https://www.gregegan.net/ORTHOGONAL/02/Motion.html) | `Interval` 取四维欧氏范数；`Frame` 在时间与指定轴平面作旋转；`Accelerate` 从静止沿固定轴走圆弧。`Encounter` 对非平行直线求最近点，两条射线同时包含交点才报告未来交会。`Momentum` 在正能量支满足 `E²+p²=m²`，动能为 `m−E`。`Collision` 用四动量三角形求两末态允许的分量，不指定微观截面。 |
| [波](https://www.gregegan.net/ORTHOGONAL/03/Waves.html) | `Wave` 满足 `κ²+ν²=1`，`κ=1/λ`，群速 `κ/ν`，相速 `−ν/κ`。储存群速的倒数，紫外端瞬达；静止波用 `Optics` 的零空间分量表示，不把无限波长当有限传播。`Intercept` 解沿射线匀速移动的点接收器，初始距离为正。 |
| [电磁学](https://www.gregegan.net/ORTHOGONAL/04/EM.html) | `Optics` 投影到传播矢量的三维正交补，沿 x 轴旋转求频移与光行差。`Charge` 取静止点电荷的余弦势及负径向导数。`Emit`、`Absorb` 由四动量守恒计算初始静止物的单光子反冲，不断言物质具有该跃迁。 |
| [热力学](https://www.gregegan.net/ORTHOGONAL/05/Thermodynamics.html)及[大腔近似](https://www.gregegan.net/ORTHOGONAL/05/ThermodynamicsExtra.html) | `Thermal` 取单粒子薄能壳 `Ω ∝ E√(m²−E²)`，熵忽略加法常数，输出逆温度及向另一系统交出总能量时的熵梯度，不给传热速率。`Cavity` 求正温大腔单位体积、单位频率谱密度，含三偏振。 |
| [球对称引力](https://www.gregegan.net/ORTHOGONAL/06/GRExtra.html) | `Gravity` 在 Λ=0 的静态源外计算局部微元、静钟、引力频移、圆轨道及逃逸速度。`Orbit` 可带 Λ，角动量和能量均按单位质量，径向导数只给大小。有限距离需积分，不能用一个微元代替。 |
| [量子力学](https://www.gregegan.net/ORTHOGONAL/07/QM.html) | `MatterWave` 为正频自由标量平面波；`Levels` 为等质量二体在近距类库仑势中的低速近似，能隙与单光子上限的比较不判定原子稳定性。 |

## 本站标定与边界

`Pulse` 选 `κ²=9/10,4/5,1/2` 三窄带，延迟乘六仅为了存入整数仪表。`ClockRun` 假设等时等长的去回两段、瞬时掉头、无引力。`Expose` 以**实测**入出光计数拟合三个教具样本：每周期净出满三份增加一格，净入满六份减少一格，余数舍去，最低零。三个样本不能唯一确定植物生理，更不能把计数直接当成能量。更换光谱、物种、曝光周期必须另行标定。

这些动作是显式求值的局部模型。没有全局边值求解器、自动多体场演化、完整量子场论、材料与生命模拟。跨宇宙接触和感知保护是剧本设定，不是从度规推导出的定律。超出模型或缺少边界条件时不给伪精确读数。
