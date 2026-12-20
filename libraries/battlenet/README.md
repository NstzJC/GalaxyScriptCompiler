# 战网模组库

从源码运行时，这个目录是默认的战网库目录。安装 wheel 后，默认位置是用户目录下的 `.galaxy-script-compiler/libraries`。可用 `--library-dir` 指定其他位置。项目配置里的 `library_dir` 相对于配置文件解析。

## 私有库登记

将自己持有的模组或源码组件目录放进 `private/`，在库目录下创建 `private.json`。使用地图 `DocumentInfo` 中的发布名，按发布区服和版本登记。本例中的路径相对于 `private.json`。

```json
{
  "cn": {
    "My Private Mod": {
      "1.13": "private/MyMod-1.13.SC2Mod",
      "1.14": "private/MyMod-1.14.s2ma"
    },
    "Another Mod": {
      "latest": "private/AnotherMod.SC2Mod"
    }
  }
}
```

只有已知版本号的副本才能满足固定版本。仅知道手头有一份可用副本时，可登记为 `latest`，用于 `0.0` 或 `latest` 声明。已登记的发布名只查本地，缺少固定版本时会提示补库。私有归档按内容哈希展开到 `private-cache/`，组件目录直接读取。保留组件的 `DocumentInfo` 即可递归加载其声明的依赖。

## 公开库下载

1. checker 先查本区服的已登记库和本地缓存。对于可以映射到本地暴雪包的 `0.0` 声明，使用所选构建的对应包。
2. 需要联网时，CLI 将区服、发布名和所需版本打印到标准错误。输入 `y`、`yes`、`是` 或 `同意` 允许查询并下载这一个依赖。`--candownload` 对本次运行中的缺失公开依赖统一授权。以 `-` 从管道读取 Galaxy 源码时，询问使用独立终端，无可用终端则跳过。
3. checker 在 SC2 Arcade 对应区服的目录中匹配完整发布名，查询指定版本的详情，仅在公开下载信息可用时向暴雪内容服务器取归档。目录覆盖范围和归档可用性随区服和版本而异。[SC2 Arcade 公共目录](https://sc2arcade.com/)
4. 下载通过大小及 SHA-256 校验后，保存 `DocumentInfo`、Galaxy 源码及 `package.json` 到 `public/<区服>/<发布名哈希>/<版本>/`。归档中列出的根 `Triggers`、`.SC2Lib`、`.TriggerLib`、`TriggerLibs/LibraryList.xml` 和本地化 `TriggerStrings.txt`、`GameStrings.txt` 也随包保存。成功导入的文件供后续离线检查使用。

旧缓存只保留了 Galaxy 源码和依赖声明。重建地图脚本需要旧包的 GUI 触发器定义时，checker 可以从已登记的私有归档或本机战网 Cache 中相同摘要的 `.s2ma` 补提取。本机缺少归档时，沿用公开包的下载授权规则。补提取会核验原先记录的 SHA-256，并将结果存到 `trigger-cache/<private 或 public>/<归档哈希>/`。缺少授权或文件不匹配时，检查结果会说明缺少触发器库定义。

曾经补提过 GUI 定义的缓存也可能缺少 `LibraryList.xml`。选中该包的独立 GUI 库时，checker 会按相同授权规则补齐注册清单。已有旧版补提目录时，新副本使用 `<归档哈希>.with-registry`。

使用 `--json` 查看 `dependencies.official_libraries.published_packages` 中的版本、来源、目录及归档哈希。`unresolved_published` 保留未满足的声明和原因。没有下载授权时依然检查可读源码；`--require-verified` 对依赖不完整的情况返回 1。

Python 调用可传入 `check_file(..., battlenet=BattleNetLibraries(region="cn", candownload=True))`。默认只查本地，也可以用接收依赖标签、返回布尔值的函数来处理授权。
