"""
WATT Build Tool v0.5
图形化打包构建工具 - 支持 GUI 和命令行模式

0.5 默认分发当前用户安装包和目录版 ZIP，共用 WebView2 运行时。
构建清单由 build_bundle.py + WATT.spec 维护，本工具负责依赖检查、
调用 PyInstaller，以及可选的 Inno Setup 安装包。
GUI 是独立的 pywebview 窗口（build_ui/），不进入便携包，也不依赖 Qt。
"""

import sys
import os
import re
import subprocess
import shutil
import argparse
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Tuple

from build_distribution import _staging_directory, build_distribution, run_cli, verify_tool_list
from build_bundle import (
    render_installer_spec,
    resolve_app_icon,
    validate_bundle,
)


# ==================== 配置常量 ====================
CONFIG_FILE = "build_config.json"
HISTORY_FILE = "build_history.json"
RELEASE_DIR = "release"
APP_EXE_NAME = "WATT"
SPEC_FILENAME = "WATT.spec"
INSTALLER_SPEC_FILENAME = "WATT_Installer.spec"
MAX_HISTORY_BUILDS = 10  # 保留最近N个构建版本
LOG_COLORS = {
    'error': '#ef4444',
    'warning': '#f59e0b',
    'info': '#10b981',
    'debug': '#6b7280',
    'default': '#d4d4d4'
}


def project_root() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def read_project_version(project_dir: str) -> str:
    """Read VERSION from version.py without importing the watt package."""
    path = os.path.join(project_dir, "version.py")
    if not os.path.isfile(path):
        return ""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""
    match = re.search(r'^VERSION\s*=\s*["\']([^"\']+)["\']', text, re.M)
    return match.group(1).strip() if match else ""


def safe_version_token(version: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "", version or "")


def release_exe_filename(version: str, mode: str = "portable") -> str:
    """On-disk name for a finished build. Default onefile has no _Portable suffix."""
    token = safe_version_token(version)
    if mode == "zip":
        return f"{APP_EXE_NAME}_{token}.zip"
    if mode == "installer":
        return f"{APP_EXE_NAME}_{token}_Installer.exe"
    return f"{APP_EXE_NAME}_{token}.exe"


def resolve_output_dir(project_dir: str, output_path: str = "") -> str:
    custom = (output_path or "").strip()
    if not custom:
        return os.path.join(project_dir, RELEASE_DIR)
    if os.path.isabs(custom):
        return custom
    return os.path.join(project_dir, custom)


def resolve_build_dir(project_dir: str, build_path: str = "") -> str:
    """Resolve the selected checkout independently of changes to the working directory."""
    return os.path.abspath(os.path.join(project_dir, (build_path or "").strip()))


def preview_output_file(project_dir: str, config: dict) -> dict:
    """Describe the file this configuration will write."""
    version = (config.get("custom_version") or "").strip() or read_project_version(project_dir) or "v1.0.0"
    mode = config.get("build_mode") or "installer"
    filename = release_exe_filename(version, mode)
    output_dir = resolve_output_dir(project_dir, config.get("output_path") or "")
    full_path = os.path.join(output_dir, filename)
    exists = os.path.isfile(full_path)
    return {
        "version": version,
        "mode": mode,
        "filename": filename,
        "output_dir": output_dir,
        "full_path": full_path,
        "exists": exists,
        "dir_exists": os.path.isdir(output_dir),
    }


def detect_build_path(project_dir: str) -> Optional[str]:
    """Locate the directory that contains app_main.py."""
    candidates = [project_dir]
    try:
        for name in os.listdir(project_dir):
            path = os.path.join(project_dir, name)
            if os.path.isdir(path):
                candidates.append(path)
    except OSError:
        pass
    parent = os.path.dirname(project_dir)
    if parent and os.path.isdir(parent):
        try:
            for name in os.listdir(parent):
                path = os.path.join(parent, name)
                if os.path.isdir(path):
                    candidates.append(path)
        except OSError:
            pass
    for path in candidates:
        if os.path.isfile(os.path.join(path, "app_main.py")):
            return path
    return None


def find_inno_setup_path(custom_path: str = "") -> Optional[str]:
    """Find iscc.exe: custom path, PATH, then common install locations."""
    custom = (custom_path or "").strip()
    if custom and os.path.isfile(custom):
        return custom
    found = shutil.which("iscc") or shutil.which("ISCC")
    if found:
        return found
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    defaults = [
        r"C:\Program Files (x86)\Inno Setup 6\iscc.exe",
        r"C:\Program Files\Inno Setup 6\iscc.exe",
        os.path.join(local_appdata, "Programs", "Inno Setup 6", "ISCC.exe") if local_appdata else "",
        str(Path.home() / "AppData/Local/Programs/Inno Setup 6/ISCC.exe"),
    ]
    for path in defaults:
        if path and os.path.isfile(path):
            return path
    return None


def path_status(kind: str, raw_path: str, project_dir: str) -> dict:
    """Status payload for the source / output path fields."""
    text = (raw_path or "").strip()
    if kind == "build":
        if not text:
            detected = detect_build_path(project_dir)
            return {
                "kind": "auto",
                "ok": bool(detected),
                "path": detected or "",
                "message": (
                    f"将使用自动检测: {detected}" if detected else "将自动检测 app_main.py 所在目录"
                ),
            }
        text = resolve_build_dir(project_dir, text)
        main_py = os.path.join(text, "app_main.py")
        if os.path.isfile(main_py):
            return {"kind": "ok", "ok": True, "path": text, "message": f"找到主程序: {main_py}"}
        return {"kind": "missing", "ok": False, "path": text, "message": f"未找到 app_main.py: {text}"}

    if not text:
        default_path = os.path.join(project_dir, RELEASE_DIR)
        return {
            "kind": "auto",
            "ok": True,
            "path": default_path,
            "message": f"将使用默认路径: {default_path}",
        }
    full = text if os.path.isabs(text) else os.path.join(project_dir, text)
    if os.path.isdir(full):
        return {"kind": "ok", "ok": True, "path": full, "message": f"路径有效: {full}"}
    return {
        "kind": "missing",
        "ok": True,
        "path": full,
        "message": f"路径不存在（将自动创建）: {full}",
    }

# ==================== 帮助文档 ====================
HELP_CONTENT = """
<h2>WATT Build Tool v0.5 - 使用帮助</h2>

<h3>📋 概述</h3>
<p>WATT Build Tool 将 0.5 WebView 产品打包为独立的 Windows 可执行文件。
默认输出当前用户安装程序和免安装 ZIP。运行时使用系统已安装的
Microsoft Edge WebView2，不再把 Qt / QFluentWidgets 打进包内。</p>

<h3>🚀 快速开始</h3>
<ol>
<li><b>检查依赖</b>: 按 requirements.txt 和 requirements-build.txt 安装依赖</li>
<li><b>配置选项</b>: 在左侧面板选择打包模式并设置构建参数</li>
<li><b>开始构建</b>: 点击"开始构建"按钮执行打包</li>
<li><b>获取结果</b>: 构建完成后在 release 目录获取 exe 文件</li>
</ol>

<h3>⚙️ 构建选项说明</h3>
<table>
<tr><td><b>打包模式</b></td><td>默认安装程序与 ZIP。也可单独生成 ZIP 或兼容单文件 EXE</td></tr>
<tr><td><b>清理缓存</b></td><td>构建前删除 build/dist 目录，确保干净构建</td></tr>
<tr><td><b>构建后验证</b></td><td>运行程序核对版本和内置工具清单。安装包和 ZIP 还会解包并逐文件核对</td></tr>
<tr><td><b>生成构建报告</b></td><td>生成 JSON 格式的构建报告，包含时间、版本等信息</td></tr>
<tr><td><b>自定义版本号</b></td><td>手动指定输出文件的版本号，留空则自动获取</td></tr>
<tr><td><b>保留历史版本数</b></td><td>仅适用于旧单文件模式。安装包和 ZIP 不自动覆盖</td></tr>
<tr><td><b>WATT主程序目录</b></td><td>指定 app_main.py 所在目录，留空则自动检测当前目录及子目录</td></tr>
<tr><td><b>打包输出目录</b></td><td>自定义 exe 文件输出路径，支持绝对路径和相对路径，留空使用默认 release 目录</td></tr>
</table>

<h3>💻 命令行模式</h3>
<p>命令行默认构建脚本所在目录，输出到该源码目录下的 release。源码和输出路径不沿用图形界面的选择。</p>
<pre>
python build_tool.py --cli                                # 默认构建安装包与 ZIP
python build_tool.py --cli --version v0.5preview          # 指定版本号
python build_tool.py --cli --mode installer               # 安装程序模式
python build_tool.py --cli --build-path D:\\watt           # 指定WATT主程序目录
python build_tool.py --cli --output D:\\release            # 指定输出目录
python build_tool.py --cli --no-clean                     # 不清理缓存
python build_tool.py --cli --log build.log                # 导出日志
python build_tool.py --help                               # 显示帮助
</pre>

<h3>📁 输出文件</h3>
<ul>
<li><b>release/WATT_vX.X.exe</b> - 兼容单文件模式</li>
<li><b>release/WATT_vX.X_Installer.exe</b> - 当前用户安装包，同时输出 WATT_vX.X.zip</li>
<li><b>release/build_report_*.json</b> - 构建报告</li>
<li><b>build_config.json</b> - 构建配置（自动保存）</li>
<li><b>build_history.json</b> - 构建历史记录</li>
</ul>

<h3>📡 安装程序模式说明</h3>
<p>安装程序模式需要预先安装 <b>Inno Setup 6</b>：</p>
<ul>
<li>下载地址: https://jrsoftware.org/isdl.php</li>
<li>安装后构建工具会自动检测 iscc.exe 位置</li>
<li>生成的安装程序支持: 开始菜单/桌面快捷方式、卸载、覆盖升级</li>
</ul>

<h3>❓ 常见问题</h3>
<p><b>Q: 构建失败怎么办？</b><br>
A: 查看构建日志了解详细错误信息，常见原因包括依赖缺失、路径问题等。</p>

<p><b>Q: 打包后程序无法运行？</b><br>
A: 确认本机已安装 Microsoft Edge WebView2 Runtime。资源清单在 build_bundle.py，
必须包含 webui 静态文件、tools/*/tool.py 与 i18n。</p>

<p><b>Q: 打包文件太大？</b><br>
A: 0.5 已排除 PySide6 / QFluentWidgets。若体积突然超过约 150MB，多半是 Qt 被误打进包，请查看构建日志。</p>

<h3>📞 技术支持</h3>
<p>Tencent</p>
"""

CLI_HELP_CONTENT = """
WATT Build Tool v0.5 - 命令行帮助
================================

用法:
  python build_tool.py [选项]

模式选择:
  --cli              启用命令行模式（默认为GUI模式）

构建选项:
  --mode MODE        打包模式: installer(默认，安装程序和 ZIP) | zip(仅 ZIP) | portable(旧单文件)
  --clean            清理旧构建文件（默认启用）
  --no-clean         不清理旧构建文件
  --version VERSION  自定义版本号
  --verify           构建后验证（默认启用）
  --no-verify        跳过验证
  --report           生成构建报告（默认启用）
  --no-report        不生成报告
  --log FILE         导出日志到指定文件

示例:
  python build_tool.py                                    # 启动GUI模式
  python build_tool.py --cli                              # 安装程序与 ZIP
  python build_tool.py --cli --version v0.5preview        # 指定版本号
  python build_tool.py --cli --mode installer             # 安装程序模式
  python build_tool.py --cli --no-clean                   # 不清理缓存
  python build_tool.py --cli --log build.log              # 导出日志到文件

输出:
  release/WATT_vX.X.exe            - 兼容单文件模式
  release/WATT_vX.X_Installer.exe  - 当前用户安装包，同时输出 WATT_vX.X.zip
  release/build_report_*.json     - 构建报告

注意:
  便携版需要目标机器已安装 Microsoft Edge WebView2 Runtime。
  安装程序模式(installer)需要预先安装 Inno Setup 6
  下载地址: https://jrsoftware.org/isdl.php
"""


# ==================== 构建配置类 ====================
class BuildConfig:
    """构建配置管理"""

    DEFAULT_CONFIG = {
        'clean_build': True,
        'custom_version': '',
        'auto_increment': False,
        'verify_build': True,
        'keep_history': MAX_HISTORY_BUILDS,
        'generate_report': True,
        'console_mode': False,
        'log_level': 'INFO',
        'output_path': '',  # 自定义输出路径，为空则使用默认release目录
        'build_path': '',  # WATT主程序目录，为空则自动检测
        'build_mode': 'installer',
        'build_format': 5,
        'inno_setup_path': '',  # Custom path to Inno Setup iscc.exe, empty for auto-detect
    }

    def __init__(self, project_dir: str):
        self.project_dir = project_dir
        self.config_path = os.path.join(project_dir, CONFIG_FILE)
        self.config = self.load()

    def load(self) -> dict:
        """加载配置"""
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, 'r', encoding='utf-8') as f:
                    saved = json.load(f)
                    if not isinstance(saved, dict):
                        raise ValueError("Build settings must be an object")
                    # v4's GUI persisted the inferred version as an override.
                    if (saved.get("custom_version") == "v4.0beta"
                            and read_project_version(self.project_dir).startswith(("v0.", "v5."))):
                        saved.pop("custom_version")
                    if "build_format" not in saved and saved.get("build_mode") == "portable":
                        saved.pop("build_mode")
                    return {**self.DEFAULT_CONFIG, **saved}
            except (ValueError, OSError, TypeError):
                logging.getLogger(__name__).warning("Using default build settings", exc_info=True)
        return self.DEFAULT_CONFIG.copy()

    def save(self):
        """保存配置"""
        try:
            with open(self.config_path, 'w', encoding='utf-8') as f:
                json.dump(self.config, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"[警告] 保存配置失败: {e}")

    def get(self, key: str, default=None):
        return self.config.get(key, default)

    def set(self, key: str, value):
        self.config[key] = value
        self.save()


# ==================== 构建历史类 ====================
class BuildHistory:
    """构建历史管理"""

    def __init__(self, project_dir: str):
        self.project_dir = project_dir
        self.history_path = os.path.join(project_dir, HISTORY_FILE)
        self.history = self.load()

    def load(self) -> List[dict]:
        """加载历史"""
        if os.path.exists(self.history_path):
            try:
                with open(self.history_path, 'r', encoding='utf-8') as f:
                    entries = json.load(f)
                    if not isinstance(entries, list) or any(not isinstance(row, dict) for row in entries):
                        raise ValueError("Build history must be a list of records")
                    return entries
            except (ValueError, OSError, TypeError):
                logging.getLogger(__name__).warning("Build history is unavailable", exc_info=True)
        return []

    def save(self):
        """保存历史"""
        try:
            with open(self.history_path, 'w', encoding='utf-8') as f:
                json.dump(self.history, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"[警告] 保存历史失败: {e}")

    def add_record(self, record: dict):
        """添加构建记录"""
        self.history.insert(0, record)
        # The current build plus up to 50 previous versions.
        del self.history[51:]
        self.save()

    def get_latest(self) -> Optional[dict]:
        """获取最近一次构建"""
        return self.history[0] if self.history else None


# ==================== 日志管理类 ====================
class BuildLogger:
    """增强的日志管理器"""

    def __init__(self, use_color: bool = True):
        self.use_color = use_color
        self.logs: List[Tuple[str, str, datetime]] = []  # (level, message, timestamp)
        self._callbacks = []

    def add_callback(self, callback):
        """添加日志回调"""
        self._callbacks.append(callback)

    def _log(self, level: str, message: str):
        """内部日志方法"""
        timestamp = datetime.now()
        self.logs.append((level, message, timestamp))

        for callback in self._callbacks:
            try:
                callback(level, message, timestamp)
            except Exception:
                logging.getLogger(__name__).debug("Build log callback disconnected", exc_info=True)

    def info(self, message: str):
        self._log('info', message)

    def warning(self, message: str):
        self._log('warning', message)

    def error(self, message: str):
        self._log('error', message)

    def debug(self, message: str):
        self._log('debug', message)

    def export(self, filepath: str) -> bool:
        """导出日志到文件"""
        try:
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(f"构建日志导出\n")
                f.write(f"导出时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write("=" * 60 + "\n\n")
                for level, message, timestamp in self.logs:
                    f.write(f"[{timestamp.strftime('%H:%M:%S')}] [{level.upper():7}] {message}\n")
            return True
        except Exception:
            return False

    def get_html(self) -> str:
        """获取带颜色的HTML日志"""
        lines = []
        for level, message, timestamp in self.logs:
            color = LOG_COLORS.get(level, LOG_COLORS['default'])
            time_str = timestamp.strftime('%H:%M:%S')
            lines.append(f'<span style="color: {color}">[{time_str}] {message}</span>')
        return '<br>'.join(lines)

    def get_plain(self) -> str:
        """获取纯文本日志"""
        lines = []
        for level, message, timestamp in self.logs:
            time_str = timestamp.strftime('%H:%M:%S')
            lines.append(f'[{time_str}] [{level.upper():7}] {message}')
        return '\n'.join(lines)


# ==================== 构建核心类 ====================
class BuildCore:
    """构建核心逻辑"""

    def __init__(self, project_dir: str, config: BuildConfig, logger: BuildLogger):
        self.project_dir = resolve_build_dir(project_dir, config.get("build_path"))
        self.config = config
        self._build_history = BuildHistory(config.project_dir)
        self.logger = logger
        self.start_time = None
        self.end_time = None
        self.output_file = None
        self._stop_requested = False
        self._active_spec = SPEC_FILENAME

    def request_stop(self):
        """请求停止构建"""
        self._stop_requested = True

    def build(self, progress_callback=None) -> Tuple[bool, str, Optional[str]]:
        """Record CLI and GUI builds in the same local history."""
        self.start_time = datetime.now()
        success, message, output = self._build(progress_callback)
        self.end_time = datetime.now()
        self._build_history.add_record({
            "timestamp": self.end_time.isoformat(),
            "success": success,
            "message": message,
            "output_file": output or "",
            "elapsed": str(self.end_time - self.start_time).split(".")[0],
            "version": self._get_version(),
            "mode": self.config.get("build_mode"),
        })
        return success, message, output

    def _build(self, progress_callback=None) -> Tuple[bool, str, Optional[str]]:
        if self._stop_requested:
            return False, "构建已取消", None
        build_mode = self.config.get('build_mode', 'installer')
        is_installer = (build_mode == 'installer')

        if build_mode not in ("installer", "zip", "portable"):
            return False, f"未知构建模式 {build_mode}", None
        total_steps = 7

        def step_prefix(n):
            return f"[{n}/{total_steps}]"

        version_path = Path(self.project_dir, "version.py").resolve()
        stamped_version = None
        initial_cwd = Path.cwd()
        try:
            original_version = version_path.read_bytes()
            # 1. Switch to project directory
            os.chdir(self.project_dir)
            self.logger.info(f"工作目录: {self.project_dir}")
            self.logger.info(f"打包模式: {build_mode}")
            if progress_callback:
                progress_callback(5)

            # Check the compiler before creating a generated spec in the checkout.
            iscc_path = self._find_inno_setup() if is_installer else None
            if is_installer and not iscc_path:
                return False, (
                    "未找到 Inno Setup (iscc.exe)！\n"
                    "请安装 Inno Setup 6: https://jrsoftware.org/isdl.php\n"
                    "或在配置中指定 iscc.exe 路径 (inno_setup_path)"
                ), None

            # Validate the checkout before removing any previous build files.
            step = 1
            self.logger.info(f"{step_prefix(step)} 生成 Spec 文件...")
            self._generate_spec()

            step += 1
            self.logger.info(f"{step_prefix(step)} 检查依赖...")
            self._install_dependencies()

            if progress_callback:
                progress_callback(10 if is_installer else 15)

            if self._stop_requested:
                return False, "构建已取消", None

            # 3. Clean old files
            step += 1
            if self.config.get('clean_build'):
                self.logger.info(f"{step_prefix(step)} 清理旧构建文件...")
                self._clean_build_files()
            else:
                self.logger.info(f"{step_prefix(step)} 跳过清理")
            if progress_callback:
                progress_callback(20 if is_installer else 25)

            # 4. Update version.py with current build time
            step += 1
            self.logger.info(f"{step_prefix(step)} 更新构建时间...")
            self._update_version_file()
            stamped_version = version_path.read_bytes()
            if progress_callback:
                progress_callback(27 if is_installer else 37)

            if self._stop_requested:
                return False, "构建已取消", None

            # 5. Run PyInstaller
            step += 1
            self.logger.info(f"{step_prefix(step)} 开始打包 (这可能需要几分钟)...")
            if is_installer:
                success = self._run_pyinstaller(progress_callback, progress_start=30, progress_end=65)
            else:
                success = self._run_pyinstaller(progress_callback, progress_start=40, progress_end=88)
            if not success:
                return False, "打包失败，请查看日志", None

            if self._stop_requested:
                return False, "构建已取消", None

            if build_mode in ("installer", "zip"):
                self.logger.info(f"{step_prefix(6)} 生成目录版 ZIP" + (" 和安装程序" if is_installer else ""))
                output = build_distribution(
                    Path(self.project_dir), Path(self._get_output_dir()), self._get_version(),
                    iscc=iscc_path, verify=self.config.get("verify_build"),
                    log=self.logger.info, stopped=lambda: self._stop_requested,
                )
                self.output_file = str(output)
                self.logger.info(f"{step_prefix(7)} 成品及校验清单已生成")
                if progress_callback:
                    progress_callback(100)
                return True, "构建成功！", self.output_file

            # Stage on the output volume so a failed copy or verification leaves the old file intact.
            version = self._get_version()
            output = Path(self._get_output_dir()) / release_exe_filename(version)
            output.parent.mkdir(parents=True, exist_ok=True)
            with _staging_directory(output.parent) as temp:
                stage = Path(temp)
                staged = stage / f"{APP_EXE_NAME}.exe"
                shutil.move(Path("dist") / staged.name, staged)
                if self.config.get("verify_build"):
                    self.logger.info(f"{step_prefix(6)} 验证构建...")
                    tools = run_cli(stage, version, stage)
                    verify_tool_list(Path(self.project_dir), tools)
                    self.logger.info(f"已核对 WATT {version} 及 {len(tools)} 个内置工具")
                if self._stop_requested:
                    return False, "构建已取消", None
                self.logger.info(f"{step_prefix(7)} 发布 {output}")
                staged.replace(output)
            self.output_file = str(output)
            self._cleanup_old_versions(output)
            if progress_callback:
                progress_callback(100)
            return True, "构建成功！", self.output_file

        except Exception as e:
            self.logger.error(f"构建出错: {str(e)}")
            import traceback
            self.logger.error(traceback.format_exc())
            return False, f"构建出错: {str(e)}", None

        finally:
            # Keep the source version stable, including after a failed build.
            os.chdir(initial_cwd)
            if stamped_version is not None and version_path.is_file() and version_path.read_bytes() == stamped_version:
                version_path.write_bytes(original_version)

    def _install_dependencies(self):
        """Use the same pinned versions as a manual source build."""
        cmd = [
            sys.executable, "-m", "pip", "install",
            "-r", "requirements.txt", "-r", "requirements-build.txt",
        ]
        self.logger.debug(f"  执行: {' '.join(cmd)}")
        result = subprocess.run(cmd, cwd=self.project_dir, capture_output=True, text=True)
        if result.stdout:
            self.logger.debug(result.stdout.strip())
        if result.returncode:
            raise RuntimeError(f"依赖安装失败: {result.stderr.strip() or result.returncode}")

    def _clean_build_files(self):
        """清理旧构建文件"""
        output = Path(self._get_output_dir()).resolve()
        for name in ("build", "dist", "__pycache__"):
            folder = Path(self.project_dir) / name
            if folder.is_dir() and not output.is_relative_to(folder.resolve()):
                self.logger.info(f"  删除 {name}...")
                shutil.rmtree(folder, ignore_errors=name == "__pycache__")

        self.logger.info("  ✓ 清理完成")

    def _update_version_file(self):
        """Update version.py with current build time and configured version."""
        version_file = os.path.join(self.project_dir, 'version.py')
        build_time = datetime.now().strftime('%Y-%m-%d %H:%M')
        version = self._get_version()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", version) or version.endswith("."):
            raise ValueError("Invalid build version. Use a release token such as v0.5.")

        content = f'''# -*- coding: utf-8 -*-
"""
WATT Version Information
This file should NOT import any third-party libraries to avoid side effects.
Auto-generated by build_tool.py — do not edit manually.
"""

# Application version
VERSION = "{version}"

# Build timestamp
BUILD_TIME = "{build_time}"
'''
        with open(version_file, 'w', encoding='utf-8') as f:
            f.write(content)
        self.logger.info(f"  ✓ version.py 已更新: VERSION={version}, BUILD_TIME={build_time}")

    def _generate_spec(self):
        """Validate the committed spec; write an installer variant when needed."""
        build_mode = self.config.get('build_mode', 'installer')
        spec_path = os.path.join(self.project_dir, SPEC_FILENAME)
        if not os.path.isfile(spec_path):
            raise FileNotFoundError(f"Missing {SPEC_FILENAME}: {spec_path}")

        problems = validate_bundle(self.project_dir)
        if problems:
            for item in problems:
                self.logger.error(f"  {item}")
            raise RuntimeError("打包资源检查失败，请查看日志")

        icon = resolve_app_icon(self.project_dir)
        self.logger.info(f"  使用 Spec: {spec_path}")
        self.logger.info(f"  应用图标: {icon}")
        self.logger.info("  资源检查通过")

        if build_mode in ("installer", "zip"):
            installer_spec = os.path.join(self.project_dir, INSTALLER_SPEC_FILENAME)
            portable = Path(spec_path).read_text(encoding='utf-8')
            Path(installer_spec).write_text(
                render_installer_spec(portable), encoding='utf-8'
            )
            self._active_spec = INSTALLER_SPEC_FILENAME
            self.logger.info(f"  ✓ 已生成目录版 Spec: {installer_spec}")
        else:
            self._active_spec = SPEC_FILENAME
            self.logger.info("  ✓ 便携模式使用仓库内 WATT.spec（单文件 EXE）")

    def _find_inno_setup(self) -> Optional[str]:
        """Find Inno Setup iscc.exe path with priority: custom config > PATH > default location"""
        found = find_inno_setup_path(self.config.get('inno_setup_path', ''))
        if found:
            self.logger.info(f"  ✓ Inno Setup found: {found}")
        return found

    def _run_pyinstaller(self, progress_callback=None, progress_start=40, progress_end=88) -> bool:
        """运行 PyInstaller"""
        try:
            cmd = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--log-level=WARN', self._active_spec]
            self.logger.info(f"  执行: {' '.join(cmd)}")
            self.logger.info(f"  工作目录: {os.getcwd()}")

            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding='utf-8'
            )

            current_progress = progress_start
            # Scale progress steps to fit within the given range
            progress_range = progress_end - progress_start
            progress_steps = {
                'Building EXE': progress_start + int(progress_range * 0.2),
                'Copying bootloader': progress_start + int(progress_range * 0.3),
                'Building PKG': progress_start + int(progress_range * 0.42),
                'Building PKG (CArchive)': progress_start + int(progress_range * 0.52),
                'Building EXE from PKG': progress_start + int(progress_range * 0.73),
                'Copying collect': progress_start + int(progress_range * 0.83),
                'Building COLLECT': progress_start + int(progress_range * 0.9),
            }

            filtered_warnings = [
                'Failed to collect submodules', 'qframelesswindow.mac',
                'qframelesswindow.linux', 'No module named', 'Hidden import',
                'not found', 'qt_material must be imported', 'AppKit.framework',
                'pkg_resources is deprecated', 'QFluentWidgets Pro', 'qfluentwidgets.com',
            ]

            for line in process.stdout:
                if self._stop_requested:
                    process.terminate()
                    return False

                line = line.strip()
                if not line:
                    continue

                # 过滤无关警告
                if any(w in line for w in filtered_warnings):
                    continue
                if 'INFO:' in line and 'Building' not in line and 'Copying' not in line and 'Appending' not in line:
                    continue

                # Key build stage messages shown as info, others as debug
                if any(kw in line for kw in ('Building', 'Copying', 'Appending', 'WARNING')):
                    self.logger.info(f"  [PyInstaller] {line}")
                else:
                    self.logger.debug(f"  [PyInstaller] {line}")

                # 更新进度
                for keyword, progress in progress_steps.items():
                    if keyword in line and current_progress < progress:
                        current_progress = progress
                        if progress_callback:
                            progress_callback(current_progress)

            process.wait()

            if process.returncode == 0 and progress_callback:
                progress_callback(progress_end)

            return process.returncode == 0

        except Exception as e:
            self.logger.error(f"  PyInstaller 错误: {str(e)}")
            return False

    def _get_version(self) -> str:
        """获取版本号"""
        custom = self.config.get('custom_version', '')
        if custom:
            return custom
        return read_project_version(self.project_dir) or "v1.0.0"

    def _get_output_dir(self) -> str:
        """获取输出目录（支持自定义路径）"""
        return resolve_output_dir(self.project_dir, self.config.get('output_path', ''))

    @staticmethod
    def _is_managed_release_exe(filename: str) -> bool:
        """Recognize conventional names in older history that did not record the build mode."""
        return bool(re.fullmatch(r"WATT_v?\d[\w.+-]*\.exe", filename))

    def _cleanup_old_versions(self, current: Path) -> None:
        """Prune only successful, distinct portable releases in this output folder."""
        keep = self.config.get("keep_history", MAX_HISTORY_BUILDS)
        previous = {}
        for record in self._build_history.history:
            if not record.get("success") or record.get("mode", "portable") != "portable":
                continue
            path = Path(record.get("output_file") or "")
            if "mode" not in record and not self._is_managed_release_exe(path.name):
                continue
            version = record.get("version") or ""
            if (path.parent == current.parent and path != current
                    and path.name == release_exe_filename(version) and path.is_file()):
                previous[path] = None
        for path in list(previous)[keep:]:
            try:
                path.unlink()
                self.logger.debug(f"  清理旧版本: {path.name}")
            except OSError as exc:
                self.logger.warning(f"  清理失败: {exc}")

    def generate_report(self, output_file: str, success: bool, message: str) -> str:
        """生成构建报告"""
        elapsed = (self.end_time or datetime.now()) - self.start_time if self.start_time else None
        elapsed_str = str(elapsed).split('.')[0] if elapsed else "N/A"

        report = {
            'timestamp': datetime.now().isoformat(),
            'success': success,
            'message': message,
            'elapsed': elapsed_str,
            'version': self._get_version(),
            'output_file': output_file,
            'project_dir': self.project_dir,
            'config': self.config.config,
        }

        # 保存报告
        report_path = os.path.join(
            self.project_dir, RELEASE_DIR, f'build_report_{datetime.now().strftime("%Y%m%d_%H%M%S")}.json'
        )
        try:
            Path(report_path).parent.mkdir(parents=True, exist_ok=True)
            with open(report_path, 'w', encoding='utf-8') as f:
                json.dump(report, f, indent=2, ensure_ascii=False)
            self.logger.info(f"构建报告已保存: {report_path}")
        except Exception as e:
            self.logger.warning(f"保存报告失败: {e}")

        return report_path


# ==================== 命令行接口 ====================
def cli_main(args):
    """命令行模式入口"""
    project_dir = os.path.dirname(os.path.abspath(__file__))

    config = BuildConfig(project_dir)
    logger = BuildLogger(use_color=False)

    # 应用命令行参数
    # Keep CLI paths independent of the last checkout and output folder selected in the GUI.
    config.config.update(clean_build=args.clean, verify_build=args.verify,
                         generate_report=args.report, custom_version=args.version or "",
                         build_mode=args.mode, output_path=args.output or "",
                         build_path=os.path.abspath(args.build_path) if args.build_path else "")

    # 添加控制台输出回调
    def console_callback(level, message, timestamp):
        time_str = timestamp.strftime('%H:%M:%S')
        print(f"[{time_str}] {message}")

    logger.add_callback(console_callback)

    logger.info("=" * 50)
    logger.info("WATT Build Tool v0.5 - CLI Mode")
    logger.info(f"Build mode: {args.mode}")
    logger.info("=" * 50)

    # 创建构建核心
    core = BuildCore(project_dir, config, logger)

    # 执行构建
    success, message, output_file = core.build()

    # 生成报告
    if args.report and output_file:
        core.generate_report(output_file, success, message)

    # 导出日志
    if args.log:
        log_path = os.path.join(project_dir, args.log)
        logger.export(log_path)
        logger.info(f"日志已导出: {log_path}")

    logger.info("=" * 50)
    logger.info(f"构建结果: {'成功' if success else '失败'}")
    logger.info(f"输出文件: {output_file or 'N/A'}")
    logger.info("=" * 50)

    return 0 if success else 1


def main():
    """主入口"""
    parser = argparse.ArgumentParser(
        description='WATT Build Tool v0.5 - 支持GUI和命令行模式',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=CLI_HELP_CONTENT
    )

    parser.add_argument('--cli', action='store_true', help='启用命令行模式（默认为GUI模式）')
    parser.add_argument('--clean', action='store_true', default=True, help='清理旧构建文件（build/dist目录）')
    parser.add_argument('--no-clean', dest='clean', action='store_false', help='不清理旧构建文件')
    parser.add_argument('--version', type=str, metavar='VERSION', help='自定义版本号（如 v2.0.0）')
    parser.add_argument('--build-path', type=str, metavar='PATH', help='源码目录，默认使用构建脚本所在目录')
    parser.add_argument(
        '--output', type=str, metavar='PATH', help='成品输出目录，相对路径以源码目录为基准，默认 release'
    )
    parser.add_argument('--verify', action='store_true', default=True, help='构建后验证文件完整性')
    parser.add_argument('--no-verify', dest='verify', action='store_false', help='跳过构建验证')
    parser.add_argument('--report', action='store_true', default=True, help='生成JSON格式的构建报告')
    parser.add_argument('--no-report', dest='report', action='store_false', help='不生成构建报告')
    parser.add_argument('--log', type=str, metavar='FILE', help='导出日志到指定文件')
    parser.add_argument('--mode', type=str, choices=['installer', 'zip', 'portable'], default='installer',
                        help='打包模式: installer(默认，安装程序和 ZIP) | zip(仅 ZIP) | portable(旧单文件)')

    args = parser.parse_args()

    if args.cli:
        return cli_main(args)

    try:
        from build_ui.app import main as gui_main
    except ImportError as exc:
        print("错误: GUI 模式需要 pywebview")
        print("请安装: pip install pywebview")
        print("或使用 --cli 参数进入命令行模式")
        print(f"原因: {exc}")
        return 1
    return gui_main()


if __name__ == "__main__":
    sys.exit(main())
