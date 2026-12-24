# GalaxyScriptCompiler 使用参考

[返回中文首页](README.md) · [English](REFERENCE.md)

[生成与构建](#生成与构建) · [本机依赖与诊断](#本机依赖与诊断) · [地图检查模式](#地图检查模式) · [自动化检查](#自动化检查) · [命令示例](#命令示例) · [检查结果状态与覆盖范围](#检查结果状态与覆盖范围)

## 生成与构建

单独导出成功时为 `status=exported`。若波次通过名称查找仅在模板或禁用对象中存在的触发器，语法正确也可能找不到目标。此时查看 `generation.unresolved_callbacks` 提供的对象、波次和位置，处理 `needs_review` 后再交付。

完整构建先用原归档核对本地录像的发布包，再把确认的身份传给临时工程和回读步骤。若构建回执含非空 `dependency_lock`，可保存为 UTF-8 的 build.json，另起进程执行 `GalaxyScriptCompiler 测试.SC2Map --offline --compile-mode saved --verify-compile --dependency-lock build.json`。生成命令也接受完整的依赖预检报告或提取出的发布包锁。没有有效发布包锁时省略该选项。

以下命令分别导出主稿和构建新副本。

```powershell
GalaxyScriptCompiler export-script 开发.SC2Map -o MapScript.galaxy --json
GalaxyScriptCompiler build-map 开发.SC2Map -o 测试.SC2Map --trigger-locale zhCN --json
```

修改触发器、自定义脚本源和独立引用文件。完整构建重新生成主稿，会丢弃只改在旧主稿里的内容。原来没有主稿也可创建入口。模板验证稿只用于检查。普通主稿和受支持的 CustomAI 波次一起写入新副本，逐份检查波次，最后在目标位置按保存稿严格复检。输出放在源工程外，不能覆盖已有文件。

Python 的 `generate_scripts(path)` 返回保存检查结果和按逻辑路径索引的字节字典。若字典为空，查看 `result.source["generation"]["issues"]`。用 `export_map_script(source, output)` 单独导出主稿，用 `build_map(source, output)` 完整构建。Python 和 GalaxyScriptCompiler 默认完整构建。

交付时要求 `status=ready_for_test`，完整构建还要核对 `compile_verified` 和 `companions_verified`。有复核项请看 `review_reasons`。若目标位置复检失败，文件可能已写出，不能单凭 `published` 交付。上述操作不会启动游戏或上传地图。

## 本机依赖与诊断

```powershell
GalaxyScriptCompiler dependencies MyMap.SC2Map --package-root "D:\StarCraft II" --json
GalaxyScriptCompiler MyMap.SC2Map --package-root "D:\StarCraft II" --offline --verify-compile --summary
```

第一步与 Python 的 `check_dependencies(path, package_root=...)` 共用解析器。返回 `compiled=false`，依赖完整退出 0，尚缺材料退出 1。完整 JSON 可用于原有的 `--dependency-lock`。检查 `dependencies.required` 中的调用者、候选、缺失原因和补充建议，`dependencies.recovery` 记录搜索依据。名称相似的本地文件只列为线索。索引保存在库目录的 `depot-index` 下，首次建立可能耗时较长。缓存失效后会重新读取对应记录，实际选包仍检查元数据和内容摘要。

第二步看 `verification.blockers` 的阶段、位置及建议操作。`diagnostic_groups` 的索引指向同一回执中的错误或警告，可能的连锁关系须在补齐依赖后重查。通过 `verification.backend` 查看实际计量覆盖。Python 和 CLI 以 `compile_verified` 判断严格通过。

`editor_panel` 预测 Build 98370 的诊断面板。链接失败时面板可能只显示警告，实际修复请看原始错误和修复点。面板行号与物理源码行号可能不同。

若 `verification.blockers` 建议 `inspect_constant_evaluation`，请检查所指源码中可能在发码时求值的表达式。举例来说，`void F(){return; DebugInt(1/0);}` 可能先发出实参取值请求，随后才删除无效代码。检查器无法确认原版怎样恢复，故保留 `constant_recovery` 缺口。纯取值的前端检查仍可能通过，严格检查会阻断。已折叠的未选分支、内联后不求值的参数另行判断。

修改 XML 后，即使严格通过也应查找 `script_text_discarded`。单行 `ScriptCode` 可能装载成空正文。代码独立成行，每行以制表符开头，结束标签另起一行并以制表符缩进。用完整报告的 `source.trigger_generation.script_text` 检查有效字节数与源码行。

依赖库按实际物理稿编译。用 `--package-root` 指定项目根，绝对本地包声明须在项目或调用方授权读取的根目录中。相对包名仍由项目根解析。缺稿或尚未确认的模组生成范围会阻止严格验收。

对模组本身的 `gui` 或 `save` 检查，`source.trigger_generation.product_verification` 说明普通单库头稿、实现稿的适用范围。当前可核验的对象限于显式命名的空无参动作与简单整数声明。两份稿都必须完整验证，实现稿必须实际读到同批头稿，且没有同名物理稿、未证输入或遗漏的正文。可用 `--require-script Triggers#LibMain_h.galaxy` 指定必须编译的生成稿。严格通过仅覆盖本次离线编译。带模板、Native 或其他未核实结构的模组仍可能得到有用的错误及逐稿结果，但不会据此确认整包通过。

## 地图检查模式

地图检查默认对齐 GUI 编译命令 1096，含可达的启用模板。没有 Triggers 时，省略模式仍允许检查保存稿。指定 `--compile-mode` 或 Python `compile_mode` 可明确要求下列入口。

| 模式 | 选择的源码 |
|---|---|
| `gui` | 含模板一遍，按当前 CustomAI 提供动态波次脚本 |
| `generated` | 普通生成稿，排除模板，沿用已有 AI 文件，适合与旧回执比较 |
| `save` | 在内存中模拟启用脚本校验的保存过程。有启用模板时先含模板检查，成功后检查普通稿。不写文件 |
| `saved` | 已保存的 MapScript.galaxy，或 `--entry` 指定的成员 |

`source.compile_passes` 记录各遍的输入摘要、实际来源、诊断数、阶段和缺口。严格通过要求全部必需遍次通过。指定 `--entry` 自动选择保存稿，与前三种显式模式冲突。导出回调默认取普通稿，GUI 验证稿不能被导出。摘要里的 `checker_version` 和 `checker_sha256` 标识启动时的模块与表，更新后重启长驻服务。比较目录不同的等价输入时可辅查 `verification.input.logical_fingerprint`，另核对实际物理胜出路径。

对使用 include 且依赖齐全的地图和模组，默认按完整指令记录统一链接、确定跳距并核算容量。独立脚本沿用紧凑布局模型。对已验证的复杂分支缺口，严格脚本也能使用记录链。Python 指定 `strict_includes=True, allow_unknown_externs=False`，CLI 使用 `--verify-compile`。捕获或优化超出预算会阻止严格验收。

查看 `source.compile_passes` 中的 `pass_index`、`unit_sha256`、`backend`、`parse_count` 和 `first_blocker`。输入证据不完整时单元摘要为空。少数后声明的公开常量影响早先同名局部时，检查器在同一份已读取文本上重放，不重新读取 include。

对照编译后端可用 `python -m galaxy_script_compiler.compare_records --code "void F(bool a,bool b){while(a){if(b){breakpoint;break;}}}" --trace`，或传入单个 Galaxy 文件和 `-I`。输出含传统布局、未优化记录、改写轨迹和最终记录。历史字段 `production` 固定为传统布局参照，正式结论请使用普通检查入口。大小和偏移相同也不能证明全部载荷相同。

单个文件或 `--code` 可带 `--function F`，它会启用 `--trace`，将记录轨迹限制在名为 F 的定义中。用 `--function "<global>"` 查看全局初始化。比较范围仍是整个编译单元。在 `initial` 和 `final` 中，跳转补丁的 `target` 保留标签编号，`target_instruction` 给出同一份记录里标签所指的指令编号，无法确定时为 `null`。

函数布局有差异时，`first_unmatched_offset` 提示首个在同一文件、行、列和关键字的所有候选边中都找不到的已知偏移。用从零开始的 `candidate_indices` 查该函数的 `candidate_offsets`。仅在找到同位置候选时提供线索，不推断重复边的一一对应关系，不改变验收结果。

## 自动化检查

在源码目录运行，或安装后把 `python -m galaxy_script_compiler` 换成 `GalaxyScriptCompiler`。

```powershell
python -m galaxy_script_compiler MyScript.galaxy --offline --verify --summary
python -m galaxy_script_compiler MyMap.SC2Map --offline --verify-compile --expected-source generated --trigger-locale zhCN --summary
python -m galaxy_script_compiler MyMap.SC2Map --offline --verify-compile --expected-source saved --entry MapScript.galaxy --require-script TriggerLibs/AI --json
```

日常改错用 `--verify`，它等价于 `--strict --require-verified`。需要同时确认链接、全部跳转与 8 MiB 字节码上限时用 `--verify-compile`。两种模式都只检查本次实际读取的脚本，均不执行游戏。使用 `--offline` 可禁止下载和询问，避免无人值守时等待输入。它与 `--candownload` 互斥。

| 退出码 | `--verify` | `--verify-compile` |
|---|---|---|
| 0 | `verified=true`，所选源码通过已覆盖的前端检查 | `compile_verified=true`，前端通过且所有适用编译阶段都已核验 |
| 1 | 存在错误、输入不完整或验收条件未满足 | 也可能只有覆盖缺口。即使 `status="frontend_ok"` 也要查看 `verification.gaps` |
| 2 | 参数或输入无法处理，请读 stderr | 同左，可能没有 JSON |

`--expected-source` 可选 `generated`、`saved`、`file`、`inline` 或 `stdin`，只核对实际来源。显式选保存稿用 `--entry`。生成失败后回退的 `saved_fallback` 不满足 `generated` 或 `saved`。可重复使用 `--require-script PATH` 要求某个物理文件或虚拟 include 路径实际参与检查。它不会额外加载文件。任一要求未满足，即使没有源码错误也退出 1。各路径结果见 `dependencies.input_requirements`。

核对虚拟 include 用省略 `.galaxy` 的逻辑名。脚本和地图均按实际路径匹配带 `.galaxy` 的请求。例如，`Combat` 接受任意已实际加载的同名来源，`Base.SC2Data/Combat.galaxy` 要求命中该成员，根目录的 `Combat.galaxy` 被其他层覆盖时会报告 `shadowed`。外部库的同名脚本不能证明地图成员已加载。

两种 JSON 均采用 UTF-8。建议模型按以下顺序读取。

1. 在 `verification.input` 核对实际选稿和 `fingerprint`。指纹包含入口、按加载顺序排列的 include 路径与内容摘要，换目录或换同名文件都可能改变指纹。原始字节和送入词法器的文本分别用 `raw_sha256` 与 `sha256` 标识。有损解码或原始 NUL 会阻止两种验收通过。
2. 读 `errors` 和 `warnings`，生成问题优先看 `trigger_object` 与 `xml_path`。摘要默认最多展示各 30 条，长源码行保留报错列附近 500 字符，`source_line_start_column` 从 1 起算。展示或编译器收集诊断时发生截断会设置 `verification.truncated`。`error_count` 与 `warning_count` 保留总数。完整 `--json` 提供已保留的全部诊断、加载路径、依赖锁信息和 `stats.suppressed_errors`。
3. 读 `verification.stages` 的 `frontend`、`dependencies`、`linking`、`jump_offsets`、`bytecode_size`。各阶段区分通过 `passed`、拒绝 `failed`、覆盖不全 `partial`、未执行 `not_run` 和不适用 `not_applicable`。结合 `verification.gaps` 定位缺口。生成时使用会话占位名、分节补名或沿用 CustomAI 波次保存稿也会阻止严格编译验收。[详细检查范围](#检查结果状态与覆盖范围)

诊断中的 `line` 和 `column` 保留报错位置。部分类型错误另附 `expression`，标明需要修改的表达式范围。行和列从 1 起算，结束位置不包含在范围内。`--no-builtin-natives` 关闭原版签名校验，会阻止 `compile_verified` 通过。

`e_paramTypeMismatch` 诊断的 `argument` 包含被调函数 `callee`、从 1 开始的形参序号 `parameter`、期望类型 `expected` 和实际类型 `actual`。生成的触发器脚本优先用函数名和形参序号定位 `argument_origin`。每次调用仅报告首次失败的参数转换。

修复前后各保存一份完整的 `--json` 报告，运行 `python -m galaxy_script_compiler.compare_coverage before.json after.json`。若入口、选稿或已加载的 include 发生变化，跳转丢失或移位，新增了未计量函数，阶段覆盖退步，或新稿未通过前端验收，工具会列出需要复核的项目并退出 1。退出 0 只表示没有发现上述变化，仍要单独看所选验收结果。退出 2 表示报告不可用，摘要不含所需的逐条证据。

完整报告中的 `stats.function_layouts` 逐个列出定义位置和已计量字节数，未知值为 `null`。查看 `stats.unmeasured_functions`、`stats.unmeasured_global_initializers` 对应项的 `blockers` 可定位未完成原因。摘要在 `verification.gaps` 中保留首个阻碍 `first_blocker`，并按受影响记录数列出前五类 `blocker_counts`。比较工具分别列出 `moved_jumps`、`removed_jumps`、`lost_jump_coverage`、`new_unmeasured_jumps` 与无法配对的 `unresolved_jumps`。位置移动是按文件、函数和关键字的唯一候选推断，仍需核对源码。

`jump_offset_bounds` 中的 `first_blocker` 为首个偏移未知的跳转提供排查线索。仅在同一文件、同一函数中有唯一操作与该原因匹配时提供。偏移量仍需通过布局测量确认。

自定义官方库可以继续用于前端检查。严格编译还要求目录构建、依赖图的编辑器摘要及实际加载的官方脚本 SHA-256 与 Build 98370 证据一致。复用 Python `OfficialLibraries` 时请保持地图和 `DocumentInfo` 的依赖声明一致。切换地图或修改依赖后重新创建这个对象。

## 命令示例

### 1. 检查独立 Galaxy 脚本

直接传入脚本即可检查其中的代码和显式 `include`。需要按地图依赖选库时，可以再传 `--document-info`。脚本所在目录和上级目录里的地图均不会自动成为入口。

```powershell
GalaxyScriptCompiler MyScript.galaxy
GalaxyScriptCompiler MyScript.galaxy --document-info "MyMap.SC2Map/DocumentInfo"
GalaxyScriptCompiler MyScript.galaxy --document-info "MyMap.SC2Map/DocumentInfo" --strict --require-verified --json
```

多个脚本可以一起传入。从地图组件目录运行下例，即使参数先写 B，只要地图入口先加载 A，B 也能使用 A 的公开声明。

```powershell
GalaxyScriptCompiler MapScript.galaxy Scripts/B.galaxy Scripts/A.galaxy --document-info DocumentInfo --strict --show-includes
```

多文件按显式地图工程、传入的 `MapScript.galaxy` 或能 include 其余输入的脚本确定入口。`DocumentInfo` 只提供库声明。JSON 的 `dependencies.loaded_includes` 记录实际加载顺序，`unreached_scripts` 列出指定入口没有读到的输入文件。没有共同入口时可以逐个检查。

单脚本预检遇到函数调用时，若调用处没有可见声明，会指出函数名和调用位置，提示检查前置依赖。若已找到声明但未找到函数体，会同时指出声明位置。这两种上下文缺口默认给警告并标记 `verified=false`。显式 `--strict-externs`（含 `--strict`）可将其作为错误，地图声明模组未取得时的处理见下文。`static` 函数必须在声明所在文件内定义。

### 2. 从命令行或标准输入传入完整脚本

独立文件默认允许部分上下文。对 `void F(){ Missing(); }`，文件模式默认给出警告并返回 `incomplete`，内联文本和 stdin 假设源码完整，返回 `failed`。`--verify` 在三种情况下均退出 1。独立文件、`--code` 和 `-` 只能选择一种。地图或项目可为内联源码提供依赖上下文。

`--code` 和标准输入使用 Galaxy 的顶层语法。一份脚本可以只含一个函数或一组声明。函数体中的语句随所属函数检查。

```bash
GalaxyScriptCompiler --strict --json --code "int Score(int p) { return p + 1; }"
echo "int Score(int p) { return p + 1; }" | GalaxyScriptCompiler - --strict
```

### 3. 直接检查 `.SC2Map` / `.SC2Mod` 档案或目录型地图

MPQ 文件和组件目录共用同一入口。传入地图时，checker 读取地图自己的 `DocumentInfo` 和 `Triggers`，用已支持的规则在内存中生成 Galaxy，然后检查源码和 include。只修改并保存了 `Triggers` 时，这条路径也能看到修改。直接传入 `.galaxy` 则检查该文件及其 include。

```bash
GalaxyScriptCompiler path/to/MyMap.SC2Map
GalaxyScriptCompiler path/to/MyMap.SC2Map --entry MapScript.galaxy
GalaxyScriptCompiler path/to/MyMod.SC2Mod --entry Base.SC2Data/TriggerLibs/MyModLib.galaxy --strict
```

`--entry` 明确选择包内已保存的脚本，适合检查快照或纯库模组。地图没有 `Triggers` 时，默认检查已保存的 `MapScript.galaxy`。有 `Triggers` 的地图可从 JSON 的 `source.trigger_generation.status` 判断本次实际检查的内容。

Python 调用 `check_sc2map(path, script_details=True)` 时，`result.source["scripts"]` 额外给出检查稿 `checked`、实际入口保存稿 `input_saved` 和比较结果 `checked_vs_input`。两份 `sha256` 分别基于编译器收到的文本按 UTF-8 编码的结果和原始文件字节。`normalized_sha256` 仅忽略保存稿开头的一个 UTF-8 BOM 与换行风格。无法严格解码时，保存稿只保留原始字节摘要。文本不同不能判定脚本过期。默认关闭这项额外读取。

启用 `script_details` 后，`result.dependencies["loaded_includes"]` 还会保留各次实际读取的原始字节摘要、UTF-8 有效性和图内成员名或外部来源。需要复用检查通过的生成稿时，可给 `check_sc2map` 传入 `on_verified_generation` 回调。只有本次 GUI 生成成功且 `verified=True` 时，回调才收到一次对应的 UTF-8 `bytes`。指定保存稿、生成回退或未通过验证时均不调用。检查器不会自动写回地图。

| 值 | 结果的适用范围 |
|---|---|
| `generated` | 已检查从当前文档生成的 Galaxy。`source_sha256` 对应这次生成的源码。生成代码的诊断尽可能给出 `trigger_object`，include 的诊断使用原文件行号。 |
| `saved_fallback` | 整图生成受阻。checker 检查包内保存的入口及其实际 include 的脚本，返回生成警告和 `verified=false`。源码诊断指向实际读取的文件，本次 GUI 改动仍待验证。 |
| `unavailable` | 无法生成，地图内也没有可检查的入口脚本。checker 给出原因并返回非零退出码。 |

遇到 `no_checkable_source`，说明包内只有空的 `TriggerData` 且没有发现 Galaxy 脚本。若这是资源依赖，请检查使用它的地图。显式传入 `--entry` 仍会检查指定路径。

有些发布图保留了故事模式的手写代码，却缺少它引用的对象名。checker 仅在分节对象与内置官方战役样本的声明、代码、引用关系均匹配且候选唯一时补齐这些名称。可在 `source.trigger_generation.section_names` 查看补入的键和值。已有名称、明确的空值和语言冲突都会保留。该恢复方式不读取待测地图的保存稿。前端通过后，仍需在编辑器里核对实际名称和本地化文本。

终端和 `--summary` 将重复的 `session_generated_name` 合并为一条。汇总时 `warning_count` 仍计全部警告，`source.trigger_generation.session_generated_name_count` 记录占位对象总数。完整 `--json` 保留每个对象的警告和 `session_generated_names` 明细。

地图靠本地化名称生成标识符、且各语言译名不同时，可传 `--trigger-locale zhCN` 选择实际使用的语言。需要自动化脚本在预检不完整时也停止，可加 `--require-verified`。该开关只检验 checker 已覆盖的前端阶段。

同一依赖包提供多个 GUI 库时，checker 用包内 `TriggerLibs/LibraryList.xml` 的登记顺序排列所需的外部库。嵌套条件、分支和循环按库中的 `ScriptCode` 模板展开。生成本地化文本时会读取地图的 `GameStrings.txt`。若缺少必要的登记信息、名称或模板规则，JSON 中的 `source.trigger_generation.detail` 会说明整图生成停在哪一步。

GUI 调用省略实参时，checker 从形参所属库读取默认值，并按引用中的库、对象类型和 ID 查找预设或其他对象。显式传入实参时只展开该实参。

地图的 `Triggers` 在 `<Root>` 同级包含 `<Library Id="…">` 时，checker 会把各库的声明和实现按 XML 顺序写进生成的 `MapScript.galaxy`。`InitLibs()` 先调用选中的外部库，再依次调用地图内嵌库。库内对象可以使用 `Variable/Name/lib_1_<对象ID>` 等本地化名称；库内源码错误会标出库 ID 和对象 ID。直接检查地图即可使用此功能。

地图引用整数或位预设时，checker 按组内启用成员的零基序号 n 计算常量值。带有效 `PresetExtends` 时整数取 `10000 + n`，位号取 `30 - n`（位号超出 0 至 30 时取值为零）。在使用处写出常量名，同时支持生成 `PresetGenIdentFunc`（`_Ident`）辅助函数。当外库省略脚本标识符或英文 `TriggerStrings.txt`（如零售版 `SwarmCampaignLib`、`swarmstoryutil`）时，checker 会按 SC2Editor 的 `Root` DFS 声明顺序与随包 `*_h.galaxy` 头文件做 1 对 1 对齐，并交叉校验已知标识符、参数个数与预设常量值，必要时回退读取包内 `TriggerStrings.txt`。

已集成的 Build 98370 触发器生成规则涵盖已核验的模板宏（`#PARAM`、`#SUBFUNCS`、`#IFHAVESUBFUNCS`、`#IFSUBFUNC`、`#AUTOVAR` 含 `parent`/`ancestor:`/`param:`、`#INITAUTOVAR`、`#DEFRETURN`、`#SMARTBREAK`、`#SMARTCONTINUE`、`#PRESETIDENT`、`#CUSTOM`）、`FlagInline` 调用点内联、`FlagCreateThread` 线程包装、`FlagOperator`/`FlagSubFunctions`（含无 `ScriptCode` 规则）、`FlagRestricted`、`FlagNoScriptPrefix`、`FlagEvent`（自动注入 `trigger t`）、`FlagCustomAI` 分派及无定义时的回退、`Deprecated` 包装、`structref<gs_...>` 结构体引用参数、`UnitRefFromVariable`/`UnitRefFromUnit` 单位引用包装、单位筛选器（`Hidden` 会置位，`e_targetFilterHidden` 不置位）、`layoutframerel`、`datetime`、`GameStrings.txt` 本地化文本与表达式，以及同包外部库+内嵌库混合排序（`LibraryList.xml` 优先，其次 `Triggers` 同级顺序）。当地图对象同时缺少 `<Identifier>` 与 `TriggerStrings` 且没有可核验的分节名称时，`check_sc2map` 会为其合成确定性 16 字母占位名以继续整图编译，并输出 `session_generated_name` 警告提示。

重建触发器时，按依赖挂载顺序逐键合并所选语言的 `GameStrings.txt`，地图内同名键优先，显式空值也会覆盖上游值。对于缺少本地化表的旧缓存，有摘要匹配的本地归档时可离线读取。若缺少归档且依赖提供了必要文本，可指定新的 `--library-dir` 重新导入完整包。

#### 离线另存地图

```powershell
python -m galaxy_script_compiler save-as "原图.SC2Map" -o "另存.SC2Map" --json
python -m galaxy_script_compiler save-as "另存.SC2Map" -o "开发/地图.SC2Map" --components
python -m galaxy_script_compiler save-as "开发/地图.SC2Map" -o "测试.SC2Map" --baseline "另存.SC2Map" --json
python -m galaxy_script_compiler save-as "开发/地图.SC2Map" -o "更新资源.SC2Map" --package-root "D:/StarCraft II" --rebuild-preload-db --json
```

输入可以是归档或组件目录，输出路径必须不存在。Python 接口为 `save_map_as(source, output, components=False, baseline=None, package_root=None, rebuild_preload_db=False)`。按 Build 98370 对照样本更新已有 v8 地图头中的版本、内容校验、依赖及本地化条目，规范已有组件清单。要求地图类型标志为 0 且有 DocumentInfo。保留脚本、MapInfo 和已有 Preload.xml，不调用编辑器。JSON 的 `verified` 对应文件核对，`changed`、`added` 列出变化。需要完全保留原有成员时使用下节的 `pack` 或 `unpack`。

可选 `--baseline` 指定原图。只有除缺失的 `Preload.xml` 和 `PreloadAssetDB.txt` 外，所有成员的路径和 SHA-256 都与原图相符，才会从原图补回缺件。缺少且无法补回的 XML 仍缺失。结果见 `preload_report`。

指定 `--package-root` 后，缺少且无法补回的资源库会尝试从本机 B98370 的 CASC 数据重建。只覆盖单一标准 Liberty、Swarm 或 Void 依赖下部分地形、光照、水面、游戏和模型设置，尚未覆盖单位、技能、任意自定义模组或整张预加载清单。已有数据库默认保留。普通另存无法重建时仍补空库，有本地数据时会给出警告。`--rebuild-preload-db` 强制重建输出副本中的数据库，遇到不支持的输入即停止，不生成目标。`preload_report.actions` 里的 `rebuilt` 表示按本机数据生成，不能保证与历史版本相同。

`compare` 和带原图的 `save-as` 在 `affected_outputs` 中列出已识别的组件变动可能影响的文件。比如改动 GameData 后，`Preload.xml` 与 `PreloadAssetDB.txt` 仍可能和原图完全相同。`unchanged` 只表示字节相同，资源是否最新需要另行验证。没有传原图时，另存的该字段为 `null`。

MapInfo 版本 31–39 按控制类型 1 和 2 更新头内玩家数，`player_count_source` 和 `player_count_changed` 给出来源和变化。缺少 MapInfo 或版本超出支持范围时保留原值，签名错误或支持版本的玩家表损坏时中止。`input_content.matched_profile` 记录输入的 CRC 匹配方式。未匹配不足以判损，输出两栏都使用完整内容 CRC。

另存按 Build 98370 的语言注册顺序和键名哈希重建地图头的本地化条目。只读已注册语言的 GameStrings.txt，文件仍保留原字节。整张语言表缺失时保留该语言旧记录，已有语言表中删除的键会从地图头移除。JSON 的 `localization` 给出重建、保留和跳过的语言，以及新增、更新、移除和顺序变化。`field_0x28_changed` 表示重建时是否将偏移 0x28 的非零值归零。原样打包和解包不改这些字段。

#### 单文件地图与组件目录互转

在源码目录运行以下命令。每个输出路径都必须是新路径，归档应放在源目录之外。安装后可将 `python -m galaxy_script_compiler` 换成 `GalaxyScriptCompiler`。

```powershell
python -m galaxy_script_compiler unpack "原图.SC2Map" -o "开发/地图.SC2Map"
python -m galaxy_script_compiler pack "开发/地图.SC2Map" -o "构建/地图.SC2Map"
python -m galaxy_script_compiler compare "原图.SC2Map" "构建/地图.SC2Map" --json
```

- `unpack` 提取归档中列明的全部普通成员。缺少组件清单或 `Triggers` 时会发出警告，只能保留实际存在的内容。
- `pack` 将目录中的所有普通文件写入 MPQ v4，包括隐藏文件和开发用文件。请把不应随地图分发的内容放到目录外。打包保留现有 `DocumentHeader`、`Triggers`、`MapScript.galaxy` 等文件的原始字节。修改 GUI 后需要另行生成脚本，打包不会自动编译、更新地图头或发布到战网。
- 两个转换命令都会回读临时结果，逐文件核对相对路径和 SHA-256，通过后才写到指定路径。这里的 `verified` 表示内容核对通过。归档索引、压缩布局、`(listfile)` 和 `(attributes)` 会重建，整包摘要可能变化。文件时间、权限、空目录不参与转换。
- `compare` 支持任意两个地图目录或归档，列出相对于左侧的 `added`、`removed` 和 `changed`。三个命令均支持 `--json`。成功返回 0，有差异返回 1，输入或转换错误返回 2。
- 需要完整的 UTF-8 成员清单和可读的传统哈希表、块表。支持未压缩、zlib 和 bzip2 成员。遇到签名、用户数据前缀、加密成员、路径冲突、链接或不支持的编码会停止。普通文件最多 131,072 个，单文件最大 512 MiB，合计最大 2 GiB，清单最大 16 MiB。

Python 接口为 `galaxy_script_compiler.unpack_map(source, output)`、`pack_map(source, output)` 和 `compare_maps(left, right)`，均返回字典。

### 4. 按地图依赖选择官方库

在 checker 源码目录运行以下命令。地图可以是组件目录，也可以是 MPQ 归档。

```powershell
python -m galaxy_script_compiler MyMap.SC2Map --strict --show-includes
```

默认使用随 checker 安装的 Build 98370 共享库。换用其他本地构建目录时可传 `--official-libs 目录`。地图模式自动读取图内的 `DocumentInfo`，展开依赖，再按脚本的 `include` 加载源码。`--show-includes` 显示命中的包和实际文件。工程内额外的源码搜索目录可以用 `-I` 指定。

地图声明 `file:Mods/Example.SC2Mod` 时，checker 可直接挂载本地组件目录或 MPQ，递归读取父依赖，并从挂载包加载 GUI 库定义和 Galaxy 脚本。位于 `Maps`、`Mods` 或 `Campaigns` 下的输入以最近一层该目录的上级作为工程根。独立地图默认使用地图所在目录。检查移到别处的地图副本时可指定 `--package-root "D:\StarCraft II"`，工程 JSON 中的 `package_root` 则相对于配置文件。已记录父链的官方包继续使用所选构建快照，锁定的发布版本沿用战网或私有库解析。已挂载的本地包列在 JSON 的 `dependencies.official_libraries.local_packages`，MPQ 按 SHA-256 缓存在库目录的 `local-cache` 下。

已取得包内容但查不到父依赖记录时，仍会检查可读取的脚本，并报告 `unknown_mod_parents`。只有这项警告时，`--strict` 退出 0，`--require-verified` 退出 1。根目录里的有效 `DocumentInfo`（例如 `<DocInfo/>`）可以证实父依赖为空。

Build 98370 的来源清单保留每个包的路径和内容哈希。旧命令 `-I libraries/blizzard/98370` 仍可使用最初的 132 份平铺脚本。新地图应使用上面的按依赖选库命令。[库目录与维护说明](libraries/blizzard/98370/README.md)

#### 战网公开库和私有库

```powershell
GalaxyScriptCompiler MyMap.SC2Map --region cn --candownload --show-includes
GalaxyScriptCompiler Scripts/MyScript.galaxy --document-info MyMap.SC2Map/DocumentInfo --region cn --strict
```

两种输入共用版本匹配规则。战网声明的 `1.13` 只接受同区服、同发布名的 `1.13`。`0.0` 或 `latest` 优先复用本地副本，有多个编号版本时选数值最高的。缺少匹配版本时，`--candownload` 允许自动查询公开目录并下载。省略开关则逐个询问，回车、拒绝或输入结束均跳过该依赖。库下载后会校验 SHA-256，再把 Galaxy 源码和依赖声明放进本地库目录。后续检查可离线复用。

默认区服为 `cn`，另支持 `us`、`eu`、`kr`。用 `--library-dir 目录` 指定项目的库目录，或在项目配置中保存 `region`、`library_dir`。私有模组按发布名和版本登记到该目录的 `private.json`，已登记的名称只查本地。公开目录未收录、未开放归档或版本缺失时，JSON 会在 `dependencies.official_libraries.unresolved_published` 给出原始声明和原因，本次 `verified` 为 `false`。[私有库登记和缓存示例](libraries/battlenet/README.md)

项目文件、显式绑定和既有公开快照按原有规则使用。缺少发布包时，checker 自动查 Windows 的 `%ProgramData%\Blizzard Entertainment\Battle.net\Cache`。它按区服、发布名、版本和声明末尾的命名空间核对 `.s2mi`、`.s2mh`，按 SHA-256 校验 `.s2ma`，并将编译所需成员提取到库目录的 `depot-cache`。其他系统或自定义位置可传 `--depot-cache`。提取出的包和普通包一样递归加载。普通试编遇到 `0.0` 时使用符合条件的本机最高版本。

| 需要做什么 | 用法 |
|---|---|
| 用历史对局约束选包 | 传 `--replay 对局.SC2Replay`。归档地图核对整个地图的 SHA-256。组件目录保留当前代码，并要求缓存中的录像根图与开发图的有序依赖声明相同。 |
| 从录像补断链 | 对归档地图，遇到发布信息断链会自动查地图同目录的录像，以及本机 SC2 账号录像目录里名称相关的录像，并核对地区和根图摘要。不同依赖集合需要显式选择录像。以录像中唯一包内名称关联的归档会标记 `method=replay_label` 和 `publication_verified=false`。 |
| 用开发会话约束选包 | 传 `--editor-log 编辑器日志.txt`。只有记录了当前输入路径的挂载表才会用于筛选，表中的 MPQ 必须处于启用状态。 |
| 下次沿用这次取得的发布包 | 用 `--json` 保存完整结果，并在下次传 `--dependency-lock 上次结果.json`。锁定有摘要的发布包。作者的组件目录和所选构建快照仍是独立输入。 |

这四个路径选项也可写入项目 JSON，字段名为 `depot_cache`、`replay`、`editor_log` 和 `dependency_lock`，相对路径从项目 JSON 所在目录解析。查看 `dependencies.official_libraries` 下的 `recovery`、`published_packages` 和 `unresolved_published` 可查到证据来源、实际选中的包及失败原因。使用录像或日志时，`session_archive_match` 描述单个发布包的字节是否在该场记录内，目录型绑定取 `null`。整图的 `verified` 仍表示编译前端检查结果。

### 5. 保存地图的预检配置

在地图工程旁保存一份 `GalaxyScriptCompiler.json`。地图输入只需填写 `target`。省略 `entry` 可检查当前触发器，填写它则检查指定的包内脚本。当 `target` 是独立脚本时，可选填 `"document_info": "Maps/MyMap.SC2Map/DocumentInfo"`。

```json
{
  "target": "Maps/MyMap.SC2Map",
  "include_dirs": ["Libraries/Base.SC2Data"],
  "strict": true
}
```

```bash
GalaxyScriptCompiler --project GalaxyScriptCompiler.json --show-includes
GalaxyScriptCompiler --project GalaxyScriptCompiler.json --json
```

配置中的磁盘路径相对于配置文件解析。临时添加的 `-I` 排在配置的库目录之前，地图内部和当前源码目录仍优先。命令行 `--entry` 可替换包内入口。显式传入另一份源码时沿用库目录和严格模式，入口改用新目标自己的默认值。`--no-strict` 可临时关闭项目的严格模式。

文本首行显示本次检查的源码来源。`--show-includes` 逐条显示由哪个文件的哪一行载入了哪份库。JSON 的 `source` 记录输入形式、路径和所选入口。若找不到入口，`entry` 为 `null`，可在 `dependencies.available_galaxy_files` 中查看候选脚本。

地图内的 include 优先使用地图成员，再查显式 `-I` 和挂载的依赖。依赖按挂载顺序从后往前查。同一包内默认依次查 Base.SC2Data、Base.SC2Assets、根目录。指定 `--include-locale zhCN` 时先查 zhCN.SC2Data 和 zhCN.SC2Assets。这个选项可以和 `--entry MapScript.galaxy` 一起使用，与生成触发器源码的 `--trigger-locale` 分开。Python 参数为 `include_locale`。

查找前，最后一个路径段的后缀会统一为 `.galaxy`。组件工程和 MPQ 都按虚拟路径查找，组件子目录不会自动成为额外的搜索根。发生同名覆盖时，`--show-includes` 还会列出低优先级文件，完整 JSON 在 `dependencies.loaded_includes[].shadowed` 中记录包名和路径。

### 6. Python API 调用

`GalaxyCompiler` 可复用。每次 `compile()` 都有独立的符号、include 和诊断状态。用 `result.to_dict(summary=True)` 获取与 `--summary` 对应的精简结果。

AI 在同一进程里反复检查短脚本时，可以复用一份配置。内置 native 签名索引只读共享，每次检查按需创建本次用到的函数符号。`builtin_natives_loaded` 表示可用签名数。每次都重新读取 include，修改依赖文件后无需清缓存。

```python
from galaxy_script_compiler import GalaxyCompiler

compiler = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False)
for text in ['void F(){DebugInt("bad");}', 'void F(){DebugInt(1);}']:
    result = compiler.compile("Main.galaxy", text)
    print(result.verified, [error.code for error in result.errors])
```

上例第一次得到 `False ['e_paramTypeMismatch']`，第二次得到 `True []`。每次传一份完整源码。地图 GUI 或需要按 DocumentInfo 挂载依赖的项目继续使用下方的文件和地图接口。

```python
from galaxy_script_compiler import check_code

res = check_code("void InitMap() { int a[5]; }")
print(res.ok, res.verified, res.status)  # False False 'failed'
print(res.to_dict())  # 结构化字典，含精确行列号、错误码 e_oldStyleDimension 及中英文提示
```

---

## 检查结果状态与覆盖范围

遇到 `reason="callback_signature_mismatch"`，先核对回调声明。若 `detail` 同时出现 `Apply arg #1` 和 `callback Work differs at parameter #2`，表示传给 Apply 的第一个实参是函数 Work，类型不同的是 Work 的第二个形参。普通调用可以把 int 实参提升为 fixed，绑定回调时则要求形参和返回类型匹配。

函数原型和定义应保持回调模板来源一致。诊断中的 `funcref<native void(int)>` 标识模板来自原生函数。写 Galaxy 源码时请在尖括号内使用函数名，例如 `funcref<DebugInt>`。

每条诊断的 `category` 帮助判断下一步该做什么。

| 分类 | 如何处理 |
| --- | --- |
| `source` | 定位到已读源码，例如传给已知函数的参数类型错误。即使同时缺库，这类错误也会继续报告。 |
| `dependency` | 检查入口、缺失的 include 和搜索目录。JSON 记录引用位置和尝试过的路径。 |
| `context` | 检查前置依赖。未见声明的调用按函数名报 `unresolved_function_declaration`，已声明但缺少函数体时报 `e_undefFunction`。其他推断名称可查看 `dependencies.inferred_externs`。保留编辑器错误码的诊断可在 `reason` 中查看细分原因。 |
| `generation` | 在 `detail` 中查看影响生成的对象或库。如果本次回退到了保存的脚本，源码诊断针对该快照。 |

当脚本的 include 都能加载、仅有 `DocumentInfo` 声明的模组未取得时，缺失模组和待确认的外部声明都记为警告。即使用 `--strict`，只有警告时也返回 0，JSON 为 `ok=true`、`verified=false`、`status="incomplete"`。需要依赖齐全才放行时，加 `--require-verified` 会返回 1。脚本直接引用的 include 找不到时，`--strict` 仍会报告错误。

JSON 输出包含 `status`（`"frontend_ok"` / `"incomplete"` / `"failed"`）、`verified`（布尔值）、`dependencies`（已加载库来源、缺失库及尝试路径、仅存根的 `natives`、推断外部符号明细）与 `coverage`：

- **本地已覆盖（Build 98370 触发器生成 + 编译前端）**：
  - 地图 `Triggers` → `MapScript.galaxy` 内存重建（已核验的模板宏、`FunctionDef` 标志、`PresetExtends`/`PresetGenIdentFunc`、`*_h.galaxy` DFS 外库符号恢复）
  - 词法分析、LALR(1) 语法分析、类型检查与语义校验
  - 前端通过后检查调用和函数值引用所需的函数体。只用作 `funcref<Sig>` 签名的 `Sig` 不需要函数体。若能确定 `if` 的常量条件，两边都检查类型，只有选中的分支参与链接。前端已有硬错误时，`coverage.referenced_functions_defined` 为 `false`。
  - 如果调用的是已定义的空函数，或直接使用了只返回常量或单个形参的函数结果，检查器会按已核验的内联规则跳过未读取实参中的链接引用。所有实参仍需通过语义检查。全局初始化、经函数引用间接调用、丢弃非空返回值以及尚未模拟的复杂函数体仍按普通调用检查。
  - `return`、`break`、`continue` 之后被删除的调用不要求函数体，语义错误和不可达警告仍保留。`for(Init(); false; Step())` 只链接初始化，`do/while(false)` 仍检查第一次循环。普通表达式的运行时短路不会自动免除链接检查。
  - 跳转越界与缺失函数体同时出现时，按模拟的链接顺序报告首错。严格检查的 `--json` 会在 `dependencies.undefined_functions` 列出所有缺失函数及首次有效引用的位置、声明文件及行号和 `static` 标志，即使首错是 `e_jumpOutOfBounds`。`--summary` 给出 `dependencies.undefined_function_count`。这两个字段仅在有缺失函数体错误时出现。宽松模式下，缺少外部定义的提示仍逐个列为警告。
  - 全局存储限额为 16 MiB，单函数局部内存限额为 32 KiB。完整 JSON 的 `stats.global_memory_bytes` 仍只统计变量。`stats.string_literal_bytes` 包含每个字符串字面量的 8 字节记录、解码后的字节和结尾零字节。`stats.global_storage_bytes` 包含前两项及 4 字节保留空间，累计达到 16,777,216 时报告 `e_noGlobalMemory`。include 文件名不计入字符串字面量。
  - **8 MiB 字节码限制**。链接成功且指令宽度全部可确定时，`coverage.bytecode_size_limit_8mb` 为 `true`。完整 JSON 和摘要都在 `stats.bytecode` 中给出 `bytes`、`last_instruction_offset`、`limit_bytes`。原版在每条指令写入前检查起始偏移。末条起始偏移达到 8,388,608 即报 `e_scriptTooLarge`，单看总字节数可能误判。可用循环或共享函数减少重复操作。
- **工程边界 — 仍需在 SC2Editor 中验证**（JSON 中通过 `editor_verification_boundaries` 字段显式标出，CLI 末尾以 `[Editor Verify]` 提示）：
  - **字节码跳转**。偏移超出 −32768 到 32767 字节时报告 `e_jumpOutOfBounds`，定位到控制语句并给出偏移值。完整 JSON 中的 `stats.jump_offsets_checked` 记录已测量条数，`stats.jump_sites` 可追踪函数、源码位置、偏移或未测原因。验收某个越界问题时，核对对应位置是否仍有测量证据。计数相同也可能对应不同位置。
  - **未能完整计量的脚本**。已核验某个跳转仍可能无法计算整体体积。完整 JSON 在体积计量不完整时提供 `stats.bytecode.unmeasured_functions` 和 `unmeasured_global_initializers` 计数，函数明细见 `stats.unmeasured_functions`。摘要不会猜测总量。前端报错、输入或依赖不完整、链接失败或链接结论存疑时跳过体积检查。
  - **无名触发器对象的会话随机命名**：同时缺少 `<Identifier>` 与 `TriggerStrings` 时，编辑器每次会话随机生成 16 字母标识符（本地以确定性占位名继续编译并报 `session_generated_name` 警告）
  - **本地未挂载 / 未公开的战网模组依赖**：缺失归档导致的跨模组符号
  - **CustomAI 波次正文**。在 `gui` 和 `save` 中按当前定义生成内存脚本。查看 `source.trigger_generation.custom_ai` 内的生成摘要、保存稿及回退原因。未支持的波次如有旧稿则显式标记缺口，无法严格通过。未能提供正文时按生成失败处理。
  - **`.SC2Mod` 内嵌 `<Library>` 的 XML 重建**：检查纯模组已保存脚本请使用 `--entry Lib<ID>.galaxy`，修改模组 GUI 触发器后请在编辑器中重编译
  - **运行时 GameData 数据表校验**：`GameLink`、`CatalogFieldPath`、`UserData` 与地图摆放对象 ID 的运行时存在性

因此，`status: "frontend_ok"` 表示“依赖完整且编译前端校验全部通过”。

---

## 常见 Galaxy 语法错误

1. **数组维度位置**：必须写 `int[10] a;`，写成 `int a[10];` 报错 `e_oldStyleDimension`。
2. **不支持块注释**：`/* ... */` 报错 `e_unexpectedComment`（仅允许 `//`）。
3. **不支持自增自减**：`i++` / `i--` 报错 `e_unexpectedOperator`（必须写 `i += 1`）。
4. **不支持预处理指令**：`#include` / `#define` 报错 `e_unexpectedDirective`（引入请写 `include "TriggerLibs/natives"`，无 `#` 且无分号）。
5. **不支持部分 C/C++ 关键字**：`switch`、`goto`、`new`、`signed`、`unsigned`。
6. **局部变量必须置顶**：所有局部变量声明必须放在函数体 `{` 最前面、任何可执行语句之前。
7. **控制流必须加花括号**：`if` / `else` / `while` / `for` / `do` 语句体必须带 `{ }`。
8. **`&&` / `||` 严格要求 `bool`**：两侧不能直接放 `int` 或 `unit`（报错 `e_expectedBoolExpr`）。
9. **`fixed` 不能隐式转 `int`**：报错 `e_noImplicitCast`（必须调用 `FixedToInt(...)`）。
10. **结构体/数组不能按值传参或整体拷贝**：传参须用 `arrayref<T>` / `structref<S>`（否则报 `e_badParameterType` / `e_noBulkCopy`），且数据引用不能用作全局变量、结构体字段或函数返回值（`e_noDataRefGlobals`）。
11. **Native 函数签名校验**：内置全部 2,874 个星际2原生函数签名，自动检查参数个数（`e_paramCountMismatch`）和参数类型（`e_paramTypeMismatch`）。

---

## 运行测试

```bash
python -m unittest discover -s tests -v
```

---

## 开源协议

GalaxyScriptCompiler 的原创代码和文档采用 [Apache License 2.0](LICENSE)。随附的官方 Galaxy 库及相关游戏资料的著作权及其他权利均归暴雪娱乐（Blizzard Entertainment, Inc.）所有，不适用 Apache-2.0。详见[权利声明](NOTICE)和[文件来源清单](libraries/blizzard/98370/catalog.json)。

## 免责声明

本项目为独立的非官方社区工具，与暴雪娱乐（Blizzard Entertainment, Inc.）无任何关联，亦未获得其认可或赞助。*StarCraft II*（《星际争霸 II》）与 *Blizzard Entertainment* 为 Blizzard Entertainment, Inc. 的商标或注册商标。
