[![English](docs/english.svg)](README.en.md)

# GalaxyScriptCompiler

**一个独立运行的《星际争霸Ⅱ》Galaxy 脚本编译检查器与地图脚本生成工具。**

这个项目要解决的核心问题是，**AI 写完触发器脚本，怎么知道自己写得对不对？**

有了 GalaxyScriptCompiler，你的 AI 可以自己运行编译检查，根据报错修改源码，再次验证。你不用每改一版就打开银河编辑器，替它编译一遍。

我通过分析银河编辑器（SC2Editor）内置编译器的具体实现，用 Python 尽可能还原了 Galaxy 脚本的解析、语义检查、函数链接、指令布局验证，以及地图触发器脚本的生成与构建。

无需启动银河编辑器，你和 AI 就可以直接检查 Galaxy 源码、读取地图与模组、生成 `MapScript.galaxy`，并构建可供测试的地图副本。项目提供命令行和 Python API，也可由独立的 MCP 服务调用。

```text
Galaxy 源码 ──────────┐
                      │
SC2Map 地图 ──────────┼── GalaxyScriptCompiler
                      │          │
SC2Mod 模组 ──────────┘          ├── 编译检查与错误诊断
                                 ├── 依赖解析与完整性检查
                                 ├── MapScript.galaxy 生成
                                 └── 地图构建与复检
```

**Python 3.10+** · **纯 Python 核心** · **支持离线运行** · **SC2Editor Build 98370** · [**Apache-2.0**](#许可)

[快速开始](#快速开始) · [工作原理](#工作原理) · [支持范围与限制](#支持范围与限制) · [命令与 API 参考](REFERENCE.zh-CN.md)

## 为什么需要 GalaxyScriptCompiler？

如果你让 AI 帮你写过星际争霸Ⅱ的触发器，可能很熟悉这句话。

> 我改好了。你打开银河编辑器编译一下，把报错发给我。

Galaxy 语言及其工具链相对封闭。AI 可以写出一段看起来很合理的代码，却很难仅凭阅读源码判断它能否通过银河编辑器的编译。好在，银河编辑器知道。

麻烦在于，每当 AI 改完一版，你都得打开或切回编辑器、加载地图、执行编译，再把报错转给 AI。它修完第一个错误，你还得再来一遍。

**我希望借助 GalaxyScriptCompiler，让你的 AI 自己完成这些检查和修正，帮你减少至少 90% 的手动编译测试。** 这是项目的设计目标，实际能省多少次操作取决于工程和依赖的完整性。

为了让 AI 用得上编译结果，项目在还原编译规则的基础上，还把检查过程做成了可反复调用的接口。AI 能读到错误码、源码位置、实际加载的文件，以及哪些问题还无法确认。

例如，AI 把一个触发器的参数从整数改成了字符串，却漏改了一处调用。磁盘上的 `MapScript.galaxy` 可能还是旧版，单查它会顺利通过。现在 AI 可以从当前触发器重新生成脚本，找到参数类型不匹配的调用，回到工程源修正，再用同一条命令复查。

这样，你可以把时间留给真正需要你判断的事情，比如奖励有没有发给正确的玩家，或者这场战斗玩起来是否有趣。

| 开发场景 | 可以完成的工作 |
|---|---|
| AI 辅助开发 | 让 AI 自行检查刚写的代码，定位错误、修改工程源并重新验证 |
| 编写 Galaxy 脚本 | 在外部编辑器中定位语法、类型和函数引用错误 |
| 修改 GUI 触发器 | 从当前工程生成脚本，尽可能将错误定位到触发器对象和 XML 节点 |
| 维护大型地图 | 检查跨文件引用、模组覆盖顺序、跳转距离和编译容量 |
| 接手历史地图 | 查找本机已有的依赖，区分缺库引起的连锁报错和源码错误 |
| 自动化构建 | 生成主脚本和配套 AI 脚本，构建新地图并复检实际写入的内容 |

## 主要特性

### Galaxy 脚本编译检查

- 词法分析、语法分析、作用域和符号解析。
- 类型检查、隐式转换、常量表达式求值，以及数组、结构体和引用类型检查。
- 内置 2,874 个原生函数（Native）签名，检查参数数量、类型和回调签名。
- 分析函数声明、定义和实际引用，模拟内联、常量折叠和部分控制流优化。
- 检查函数链接、跳转偏移、局部与全局存储，以及可计量的字节码容量。

### 地图、模组与依赖

- 直接读取 `.SC2Map`、`.SC2Mod` 的 MPQ 归档或组件目录。
- 解析 `DocumentInfo` 中的依赖，递归加载所需的官方库、本地模组和触发器库。
- 按加载和覆盖顺序解析 `include`，记录实际使用的文件及其来源。
- 从本机已有的战网缓存和录像记录中查找依赖。身份或版本不足以确认时，列出候选、缺失材料及补充建议。

### 自动生成脚本与构建地图

- 解析 GUI 触发器、函数、变量、参数、跨库引用和本地化名称。
- 从 `Triggers` 重建 `MapScript.galaxy`，并从受支持的 CustomAI 定义生成 AI 波次脚本。
- 分别模拟 GUI 编译和保存校验，处理模板参与检查时产生的不同脚本。
- 导出主脚本、打包或解包地图、比较归档内容，或将重新生成的脚本写入新的地图副本并读回复检。

## 快速开始

核心工具运行时只依赖 Python 标准库。使用 **Python 3.10 或更高版本**，在包含 `pyproject.toml` 的项目目录中安装。

```sh
python -m pip install .
GalaxyScriptCompiler --version
```

也可以直接从源码运行，将下文的 `GalaxyScriptCompiler` 换成 `python -m galaxy_script_compiler`。

### 第一次编译检查

无需准备地图。先试一个常见的 C 风格数组声明。

```sh
GalaxyScriptCompiler --code "void InitMap() { int score[4]; }" --offline --verify-compile
```

检查器会指出第 1 行第 29 列的错误，并给出错误码 `e_oldStyleDimension`。Galaxy 要求将数组维度写在类型后面。

```sh
GalaxyScriptCompiler --code "void InitMap() { int[4] score; }" --offline --verify-compile
```

这次会看到 `[Compile] verified`，退出码为 `0`。

### 检查自己的工程

将下面的路径替换为实际文件。检查过程不会写回源工程。`--offline` 禁止联网获取依赖和交互询问。

```sh
GalaxyScriptCompiler "Scripts/Combat.galaxy" --offline --verify-compile
GalaxyScriptCompiler "MyMap.SC2Map" --offline --verify-compile
GalaxyScriptCompiler "MyMod.SC2Mod" --offline --verify-compile
```

如果同时出现大量未声明函数或找不到 `include`，可以先单独检查依赖。

```sh
GalaxyScriptCompiler dependencies "MyMap.SC2Map" --json
```

该命令只查本机，不执行编译。查看 `dependencies.required` 了解缺少什么、哪个地图或模组需要它，以及如何补充。若模组位于自定义工程目录，可在预检和正式检查时都指定 `--package-root`。

## 工作原理

### 编译规则从哪里来？

GalaxyScriptCompiler 以 **SC2Editor Build 98370** 为参考版本。项目通过静态逆向分析研究编辑器的语法表、语义归约动作、指令生成、优化和触发器生成流程，再用 Python 独立实现相应行为。

| 方法 | 要回答的问题 |
|---|---|
| 原版静态分析 | 编辑器如何处理一条语句、一个函数引用或一个触发器对象？ |
| 原版编译与保存对照 | 对同一份输入，编辑器是否接受、首先报告哪条错误、实际写出了什么？ |
| 自动化差分与回归 | 哪个最小输入能重现差异？修正后，原先正确的行为是否仍然成立？ |

这些研究用于开发和验证编译规则。日常使用时，编译过程在本地完成，无需连接原版编辑器进程。

### 从工程源到编译结果

```mermaid
flowchart TD
    A["Galaxy 源文件"] --> I["入口脚本与 include 解析"]
    B["SC2Map 地图 / SC2Mod 模组"] --> C["读取工程组件与依赖"]
    C --> D["确定库的加载和覆盖顺序"]
    D --> E["从当前触发器生成脚本"]
    D --> F["读取已有脚本"]
    E --> I
    F --> I
    I --> G["词法与语法分析"]
    G --> H["类型、作用域与符号解析"]
    H --> J["分析函数引用与控制流"]
    J --> K["模拟指令生成、优化与布局"]
    K --> L["检查链接、跳距和容量"]
    L --> M["编译诊断与验证报告"]
```

### 为什么语法正确的脚本仍然可能编译失败？

下面的脚本声明了一个发放奖励的函数，但没有提供函数体。

```galaxy
void GiveReward();

void InitMap() {
    if (true) {
        GiveReward();
    }
}
```

声明已经说明了参数和返回类型，所以检查器能够判断调用是否合法。到了链接阶段，保留下来的调用还需要找到函数体。单独编译这个例子会得到 `e_undefFunction`。

只改动一处条件，就能看出语义检查和链接检查的区别。

| 条件与调用 | 编译结果 | 原因 |
|---|---|---|
| `if (true) { GiveReward(); }` | `e_undefFunction` | 调用被保留，缺少函数定义 |
| `if (false) { GiveReward(); }` | 严格通过 | 常量条件排除了该分支，链接时不再需要函数体 |
| `if (false) { GiveReward(1); }` | `e_paramCountMismatch` | 即使分支不会执行，参数数量仍须符合声明 |

### 为什么还要模拟指令布局？

循环、条件分支和提前返回都可能产生跳转。跳转需要跨越多少字节，取决于最终保留了哪些指令、每条指令有多宽，以及目标落在什么位置。即使两段源码行数相同，内联和优化也可能使它们产生不同的跳转距离。

| 编译限制 | Build 98370 的检查范围 |
|---|---:|
| 有符号跳转偏移 | −32,768 至 32,767 字节 |
| 单函数局部存储 | 32 KiB |
| 全局存储 | 16 MiB |
| 字节码容量 | 8 MiB |

检查器使用适用的指令或布局模型计算这些限制。无法可靠确定指令宽度或跳转目标时，会在报告中列出未完成的验证项。指令模型用于判断编译结果，工具不导出可独立执行的 Galaxy 虚拟机字节码。

## 地图脚本是怎样生成的？

**`MapScript.galaxy` 是自动生成的构建产物。** 开发者维护的是触发器定义、CustomAI 工程源和独立的 Galaxy 脚本。完整构建会重新生成主脚本，仅写在旧 `MapScript.galaxy` 中的修改会丢失。

```mermaid
flowchart TD
    A["Triggers · 触发器定义"] --> E["解析触发器对象"]
    B["TriggerLibs · 触发器库"] --> E
    C["TriggerStrings · 本地化名称"] --> F["恢复名称并绑定跨库引用"]
    D["依赖模组"] --> F
    E --> F
    F --> G["生成 MapScript.galaxy"]
    H["CustomAI · 波次定义"] --> I["生成配套 AI 脚本"]
    G --> J["检查主脚本与各份波次脚本"]
    I --> J
    J --> K["写入新地图副本"]
    K --> L["重新读取并检查保存的脚本"]
```

### 为什么 GUI 编译成功，另存地图却会失败？

在一组原版对照中，两份地图的主脚本完全相同，GUI 编译也都通过。区别只有一处。第一张地图把某个函数的定义和调用都放在第二份 AI 波次脚本里。第二张地图把函数定义移到了第一份波次脚本，调用仍留在第二份。

第一张地图保存成功。第二张地图在保存时报告找不到该函数。原因是保存过程中还会单独检查波次脚本，第二份脚本无法直接使用第一份里定义的函数。

因此，完整构建会分别验证主脚本和配套脚本，并对最终写出的地图进行复检。

### 选择要检查的脚本

地图默认按 GUI 编译方式检查。缺少 `Triggers` 时，默认入口可能使用已有保存稿。刚改完触发器时，可以明确要求检查本次生成的代码。

```sh
GalaxyScriptCompiler "MyMap.SC2Map" --compile-mode gui --expected-source generated --offline --verify-compile
```

| `--compile-mode` | 实际检查的内容 | 适用场景 |
|---|---|---|
| `gui` | 当前触发器、启用的模板和受支持的动态 AI 波次 | 检查刚完成的 GUI 修改 |
| `generated` | 不含模板的普通生成稿，沿用已有 AI 文件 | 对比常规生成结果 |
| `save` | 在内存中模拟保存校验，按需先检查模板，再检查普通稿 | 写文件前验证保存流程 |
| `saved` | 地图中实际保存的脚本 | 检查已有成品或复查构建输出 |

### 导出脚本与构建地图

只想阅读生成代码时，使用 `export-script` 单独导出普通主脚本。需要交给玩家测试时，使用 `build-map` 生成包含配套脚本的新地图。

```sh
GalaxyScriptCompiler export-script "MyMap.SC2Map" -o "MapScript.galaxy" --json
GalaxyScriptCompiler build-map "MyMap.SC2Map" -o "MyMap-Test.SC2Map" --json
```

两条命令都要求使用源工程之外尚不存在的输出路径。原图保持不变。

- 导出成功时返回 `status=exported`，只写出主脚本。
- 完整构建后，确认 `status=ready_for_test`、`compile_verified=true` 和 `companions_verified=true`。
- 若返回 `needs_review`，请先查看 `review_reasons`。文件已经写出，也可能仍有需要核实的内容。

## Python API 与自动化

如果你的 AI 可以运行命令行工具，可以直接把下面这段要求加入项目的开发说明。

> 每次修改触发器后，运行 `GalaxyScriptCompiler "MyMap.SC2Map" --compile-mode gui --expected-source generated --offline --verify-compile --json`，将地图名换成实际路径。确认检查的是本次生成的代码。发现源码错误就修改工程源并复查。遇到缺失依赖或无法验证的规则，说明缺了什么。只有 `compile_verified=true` 时才报告编译检查通过。

也可以在 Python 中直接检查 AI 生成的独立脚本。

```python
from galaxy_script_compiler import check_code

result = check_code(
    "void InitMap() { int[4] score; }",
    strict_includes=True,
    allow_unknown_externs=False,
)

print(result.compile_verified)  # True
for error in result.errors:
    print(error.code, error.line, error.column)
```

命令行可用 `--json` 获取完整报告，或用 `--summary` 获取摘要。集成到 CI 或 AI 开发流程时，首先确认本次实际检查了哪份代码，再决定是修改源码、补齐依赖，还是交给编辑器复核。

| 字段 | 回答的问题 |
|---|---|
| `source.compile_passes` | 地图检查使用了哪些输入，执行了哪几遍编译？ |
| `ok` | 是否没有发现硬错误？ |
| `verified` | 前端检查及其输入要求是否满足？ |
| `compile_verified` | 链接、跳距和容量等适用的编译检查是否也已完成并通过？ |
| `verification.blockers`、`verification.gaps` | 什么阻止了严格通过，还有哪些规则或输入未能确认？ |
| `errors`、`diagnostic_groups` | 具体错误在哪里，哪些诊断可能有共同原因？ |
| `dependencies.required` | 哪些依赖需要补充或确认？ |

使用 `--verify-compile` 时，退出码 `0` 表示严格通过，`1` 表示发现错误或未能完整验证，`2` 表示参数或输入无法处理。**验证不完整时，源码本身可能完全合法。** 若报告指出缺少模组，先补齐依赖再处理关联的未声明符号。

## 可靠性与原版对照

以下数据来自 **0.6.0 系列与 SC2Editor Build 98370** 的对照。0.7.0 调整了包名和发布方式，未重新执行原版盲测。

| 验证项目 | 结果 |
|---|---|
| 132 份历史原版实编样本 | 接受与拒绝结论全部相符 |
| 独立对照中原版接受的 16 例 | 14 例严格通过，2 例模组保存未确认 |
| 独立对照中原版拒绝的 10 例 | 10 例首错码相符，其中 7 例面板位置相符 |
| 88 份地图归档 | 默认入口严格通过 70 份，其中 12 份只能核验保存稿 |
| 具备完整构建条件的 58 份地图 | 58 份全部构建成功，并通过新进程读回复检 |

独立对照共观察 32 例，其中 6 例的 XML 正文在载入时已被截断，未能检验预定行为，因此单列。地图样本也存在共享库和重复工程。以上结果说明了已验证的范围，不能据此推算任意地图的准确率。

## 支持范围与限制

| 能力 | 支持情况 | 需要注意的边界 |
|---|---|---|
| Galaxy 语法、类型与函数调用 | 支持 | 以 Build 98370 为参考，其他版本可能存在差异 |
| 跨文件引用、链接与指令布局 | 按覆盖范围验证 | 复杂内联、控制流和无法计量的指令可能阻止严格通过 |
| 地图与模组读取 | 支持 | 本机缺少所需归档或发布身份不明确时，依赖解析可能不完整 |
| GUI 与 CustomAI 生成 | 按工程结构支持 | 特殊模组库、会话名称、模板和动态回调可能需要编辑器复核 |
| 已保存脚本检查 | 支持 | 仅凭保存稿无法还原原始 GUI 触发器，也无法证明最近的改动已生效 |
| 完整地图构建 | 支持符合条件的 `.SC2Map` | 需要可重建的工程源、地图头和 `DocumentInfo`。生成文本和行号可能与原版不同 |
| 游戏运行与战网发布 | 不提供 | 游戏数据引用、事件时序和玩法表现需要在游戏中验证 |

## 更多文档

- [命令与 Python API 参考](REFERENCE.zh-CN.md) · 项目配置、依赖锁、归档转换、编译覆盖与诊断字段
- [本机模组库](libraries/battlenet/README.md) · 私有依赖登记与缓存目录
- [版本变更](CHANGELOG.md) · 0.7.0 起使用 `galaxy_script_compiler` 导入和启动模块，命令行统一使用 `GalaxyScriptCompiler`。已有本机库可通过 `--library-dir` 指定。

## 许可

GalaxyScriptCompiler 的原创代码和文档采用 [Apache License 2.0](LICENSE)。

随附的《星际争霸Ⅱ》官方 Galaxy 库、脚本、触发器定义和本地化文本的著作权及其他权利均归**暴雪娱乐（Blizzard Entertainment, Inc.）**所有。Apache-2.0 不适用于这些资料。详见[权利声明](NOTICE)和[文件来源清单](libraries/blizzard/98370/catalog.json)。

本项目为独立的非官方社区工具，与暴雪娱乐无隶属关系，亦未获得其认可或赞助。
