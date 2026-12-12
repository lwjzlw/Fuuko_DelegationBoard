"""Package only redistributable client materials. Do not include machine-bound exports."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import tomllib
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]


def package():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    wheel = ROOT / "dist" / f"delegation_board-{version}-py3-none-any.whl"
    target = wheel.with_name(f"delegation-board-{version}-team.zip")
    with ZipFile(wheel) as z:
        if z.testzip() is not None:
            raise ValueError("安装包校验失败")
        docs = z.read("delegation_board/resources/CLIENTS.md")
        skill = z.read("delegation_board/resources/skill/SKILL.md")
    readme = f"""# AI 协作委托台 {version}

使用 Python 3.11 及以上版本。解压后，在自己电脑上的独立 Python 环境中进入解压目录。使用 MCP 时运行下面的安装命令，pip 会安装额外依赖。只有命令行需求时去掉文件名后的 [mcp] 即可。

```sh
python -m pip install "./{wheel.name}[mcp]"
ai-delegate --version
ai-delegate export-clients ./my-clients
```

查看 [各端接入方法](CLIENTS.md)。每个人只需配置自己选用的助手。安装包内的技能可单独使用。MW 本机扩展需工作台自身支持，未装扩展时可用 CLI。

由发布人提供团队 Git 协调仓和统一分支。每个人使用自己的克隆、人员 ID 及 AI 账号。在本机执行 `ai-delegate config set --board-path "你的克隆目录"`。已有协调仓不要重新初始化。先用 `ai-delegate person list --json` 查找自己，未登记时才用 `ai-delegate person register "显示名" --json`。绑定身份后运行 `ai-delegate validate --json`。使用团队仓前请与团队确认同步规则。

只分享这个压缩包或原始安装包。不要分享 my-clients、账号、凭据或个人配置。

安装包 SHA-256 为 `{sha256(wheel.read_bytes()).hexdigest()}`。
"""
    members = {"README.md": readme.encode(), "CLIENTS.md": docs,
               "skills/ai-delegation/SKILL.md": skill, wheel.name: wheel.read_bytes()}
    private = [str(Path.home()), str(ROOT)]
    with ZipFile(BytesIO(members[wheel.name])) as contents:
        for data in [*members.values(), *(contents.read(key) for key in contents.namelist())]:
            if any(path.replace("\\", sep).encode() in data for path in private for sep in ("/", "\\")):
                raise ValueError("发现本机路径，停止打包")
    with ZipFile(target, "x", ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    with ZipFile(target) as archive:
        assert archive.testzip() is None and set(archive.namelist()) == set(members)
        assert all(archive.read(name) == data for name, data in members.items())
    print(target.name, sha256(target.read_bytes()).hexdigest())


if __name__ == "__main__":
    package()
