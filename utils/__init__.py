"""
工具模块
包含通用工具函数和类
"""
# 使用增强版日志系统（向后兼容）
from .enhanced_logger import (
    LogManager,          # 兼容旧接口
    get_logger,          # 新接口（推荐）
    setup_default_logging,  # 快速设置
    EnhancedLogManager,  # 完整功能
    LogLevel,            # 日志级别枚举（统一使用 enhanced_logger 版本）
)

__all__ = [
    'LogManager',        # 兼容旧接口
    'LogLevel',          # 日志级别枚举
    'get_logger',        # 新接口
    'setup_default_logging',
    'EnhancedLogManager',
]
