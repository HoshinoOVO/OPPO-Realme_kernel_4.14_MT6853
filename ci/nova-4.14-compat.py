#!/usr/bin/env python3
"""
SukiSU-Nova 在 Linux 4.14（非 GKI）上的兼容修补。

在 workflow 的 "Setup KernelSU" 步骤里、Nova setup.sh 之后执行：

    python3 ci/nova-4.14-compat.py

做三件事（全部幂等，可重复执行）：

1. kernel_includes.h
   linux/static_call.h 是 5.10+ 头文件，Nova 无条件 include 会导致编译失败；
   Nova 代码本身并未使用 static_call，加版本守卫即可。

2. kernel_compat.h
   KSU_CAN_USE_KPM 的守卫被误写成 4.4（注释明确说 KPM 仅支持 5.10+），
   4.14 上会把 extension/kpm/kpm.c 编进来，其中 access_ok() 用的是 5.x 的
   两参数签名，4.14 是三参数宏 -> 编译失败。把守卫改回 5.10。

3. include/uapi/supercall.h
   KERNEL_SU_UAPI_VERSION 6 -> 7（官方 KernelSU 管理器为 UAPI 7，否则提示「需要更新内核」）。

4. kernel_compat.h 末尾（总 #endif 之前）注入 4.14 缺失符号的兼容层：
   - kvcalloc()                : 4.18+，4.14 只有 kvmalloc_array()
   - strncpy_from_user_nofault : 5.8+，4.14 的 mm/maccess.c 只有
                                 strncpy_from_unsafe()；映射到 KSU 自带的
                                 ksu_strncpy_from_user_nofault()（其内部在
                                 <5.3 走 set_fs(USER_DS)+pagefault_disable 路径）
   注意宏必须放在文件末尾，否则 5.8+ 分支里的同名调用会自递归。
"""

import pathlib
import re
import sys

KSU_KERNEL = pathlib.Path("KernelSU/kernel")

STATIC_CALL_MARKER = "nova-4.14-compat: static_call"
SHIM_MARKER = "KSU_4_14_COMPAT_SHIM"

SHIM = """
/* ========== 4.14 compat shim (KSU_4_14_COMPAT_SHIM) ========== */
#if LINUX_VERSION_CODE < KERNEL_VERSION(4, 18, 0)
static inline void *kvcalloc(size_t n, size_t size, gfp_t flags)
{
    return kvmalloc_array(n, size, flags | __GFP_ZERO);
}
#endif
#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 8, 0) && !defined(KSU_HAS_STRNCPY_FROM_USER_NOFAULT)
#define strncpy_from_user_nofault(dst, src, count) \\
    ksu_strncpy_from_user_nofault((dst), (src), (count))
#endif
"""

failures = []


def report(name, ok, detail=""):
    print(("[ok]   " if ok else "[FAIL] ") + name + (("  " + detail) if detail else ""))
    if not ok:
        failures.append(name)


def read(path):
    return path.read_text(encoding="utf-8")


def write(path, text):
    path.write_text(text, encoding="utf-8")


def fix_static_call():
    """给 linux/static_call.h 加 5.10 版本守卫。"""
    path = KSU_KERNEL / "kernel_includes.h"
    src = read(path)
    if STATIC_CALL_MARKER in src:
        report("kernel_includes.h: static_call.h 守卫", True, "已存在，跳过")
        return
    guarded = (
        "/* %s: linux/static_call.h 是 5.10+ 头文件，Nova 并未使用 static_call */\n"
        "#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 10, 0)\n"
        "#include <linux/static_call.h>\n"
        "#endif" % STATIC_CALL_MARKER
    )
    if "#include <linux/static_call.h>" not in src:
        report("kernel_includes.h: static_call.h 守卫", False, "未找到原始 include，Nova 版本可能已变化")
        return
    src = src.replace("#include <linux/static_call.h>", guarded, 1)
    write(path, src)
    report("kernel_includes.h: static_call.h 守卫", True, "已插入")


def fix_kpm_guard():
    """KSU_CAN_USE_KPM 的 4.4 守卫是笔误，应为 5.10。"""
    path = KSU_KERNEL / "kernel_compat.h"
    src = read(path)
    pattern = re.compile(
        r"#if LINUX_VERSION_CODE >= KERNEL_VERSION\(4, 4, 0\)\n#define KSU_CAN_USE_KPM"
    )
    if not pattern.search(src):
        # 已经是 5.10（或 Nova 上游修好了）都算通过
        ok = re.search(r"#if LINUX_VERSION_CODE >= KERNEL_VERSION\(5, 10, 0\)\n#define KSU_CAN_USE_KPM", src)
        report("kernel_compat.h: KPM 守卫", bool(ok), "无需修改" if ok else "未找到守卫，Nova 版本可能已变化")
        return
    src = pattern.sub(
        "#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 10, 0)\n#define KSU_CAN_USE_KPM", src, count=1
    )
    write(path, src)
    report("kernel_compat.h: KPM 守卫 4.4 -> 5.10", True, "已修改")


def inject_shims():
    """在 kernel_compat.h 总 #endif 之前注入 4.14 缺失符号兼容层。"""
    path = KSU_KERNEL / "kernel_compat.h"
    src = read(path)
    if SHIM_MARKER in src:
        report("kernel_compat.h: 兼容层注入", True, "已存在，跳过")
        return
    idx = src.rstrip().rfind("#endif")
    if idx < 0:
        report("kernel_compat.h: 兼容层注入", False, "未找到结尾 #endif")
        return
    src = src[:idx] + SHIM + "\n" + src[idx:]
    write(path, src)
    report("kernel_compat.h: 兼容层注入", True, "kvcalloc + strncpy_from_user_nofault")


def fix_uapi_version():
    """官方 KernelSU 管理器是 UAPI 7；Nova builtin 仍为 6，管理器会提示「需要更新内核」。

    UAPI 7 相对 6 只是新增命令（ksu_check_fastbootd_cmd、UID 策略快照），
    没有改动既有结构体布局，因此提升版本号是安全的；Nova 未实现的 7 号
    命令会返回 EOPNOTSUPP，管理器按需降级。
    """
    path = KSU_KERNEL / "include/uapi/supercall.h"
    src = read(path)
    if "KERNEL_SU_UAPI_VERSION, 7" in src:
        report("include/uapi/supercall.h: UAPI 版本", True, "已是 7，跳过")
        return
    pattern = re.compile(r"KERNEL_SU_UAPI_VERSION,\s*6")
    if not pattern.search(src):
        report("include/uapi/supercall.h: UAPI 版本", False, "未找到 UAPI 6 定义，Nova 版本可能已变化")
        return
    src = pattern.sub("KERNEL_SU_UAPI_VERSION, 7", src, count=1)
    write(path, src)
    report("include/uapi/supercall.h: UAPI 6 -> 7", True, "已修改")


def main():
    if not KSU_KERNEL.is_dir():
        print("错误: 找不到 KernelSU/kernel，请在 Nova setup.sh 之后执行", file=sys.stderr)
        return 2
    fix_static_call()
    fix_kpm_guard()
    inject_shims()
    fix_uapi_version()

    if failures:
        print("\n失败项: " + ", ".join(failures), file=sys.stderr)
        return 1
    print("\n4.14 兼容修补完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
