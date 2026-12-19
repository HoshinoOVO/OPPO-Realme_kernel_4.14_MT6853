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
   KERNEL_SU_UAPI_VERSION 保持 6（不要改成 7：SukiSU-Nova ksud 会做 UAPI 一致性校验，
   不匹配时 on_post_fs_data 直接跳过 -> 模块不加载、ksud 秒退）。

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
    if SHIM_MARKER in src or "static inline void *kvcalloc" in src:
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
    """保持 Nova 原生 UAPI 6（不要改成 7）。

    SukiSU-Nova 的 ksud（管理器 v3.0.0-r1 等）在 on_post_fs_data() 开头会调用
    ksucalls::ensure_uapi_version_matched()，比较内核 GET_INFO 返回的 uapi_version
    与 ksud 自带的 KERNEL_SU_UAPI_VERSION(=6)。不一致时直接 bail + return Ok(())，
    于是 post-fs-data / services / boot-completed 全部被跳过：
      - 模块不加载
      - ksud 进程秒退（看起来像「ksud 死了」）
    之前为适配官方 KernelSU 管理器（UAPI 7）曾把这里改成 7，导致上述问题，已回退。
    """
    path = KSU_KERNEL / "include/uapi/supercall.h"
    src = read(path)
    if "KERNEL_SU_UAPI_VERSION, 6" in src:
        report("include/uapi/supercall.h: UAPI 版本", True, "保持原生 6（ksud 要求匹配）")
        return
    pattern = re.compile(r"KERNEL_SU_UAPI_VERSION,\s*\d+")
    if not pattern.search(src):
        report("include/uapi/supercall.h: UAPI 版本", False, "未找到 UAPI 定义，Nova 版本可能已变化")
        return
    src = pattern.sub("KERNEL_SU_UAPI_VERSION, 6", src, count=1)
    write(path, src)
    report("include/uapi/supercall.h: UAPI 版本", True, "已改回 6")


def add_compat_features():
    """注册 selinux_hide / avc_spoof 两个 4.14 特性。"""
    feat_h = KSU_KERNEL / "include/uapi/feature.h"
    feat_c = KSU_KERNEL / "policy/feature.c"
    main_c = KSU_KERNEL / "ksu_main.c"
    new_c = KSU_KERNEL / "feature/compat_features_4_14.c"

    src = read(feat_h)
    if "KSU_FEATURE_AVC_SPOOF" in src:
        report("uapi/feature.h: avc_spoof 特性位", True, "已存在，跳过")
    else:
        if "KSU_FEATURE_MOUNT_HIDE = 16," not in src:
            report("uapi/feature.h: avc_spoof 特性位", False, "未找到 MOUNT_HIDE 定义")
        else:
            # 必须放在 MOUNT_HIDE 之后，KSU_FEATURE_MAX 才会变成 10004
            src = src.replace(
                "KSU_FEATURE_MOUNT_HIDE = 16,",
                "KSU_FEATURE_MOUNT_HIDE = 16,\n\n    KSU_FEATURE_AVC_SPOOF = 10003,",
                1,
            )
            write(feat_h, src)
            report("uapi/feature.h: avc_spoof 特性位", True, "id 10003 已插入")

    src = read(feat_c)
    if "avc_spoof" in src:
        report("policy/feature.c: avc_spoof 名称映射", True, "已存在，跳过")
    else:
        anchor = '[KSU_FEATURE_SELINUX_HIDE] = "selinux_hide",'
        if anchor not in src:
            report("policy/feature.c: avc_spoof 名称映射", False, "未找到 selinux_hide 映射")
        else:
            src = src.replace(anchor, anchor + '\n    [KSU_FEATURE_AVC_SPOOF] = "avc_spoof",', 1)
            write(feat_c, src)
            report("policy/feature.c: avc_spoof 名称映射", True, "已插入")

    if new_c.exists() and "KSU_4_14_COMPAT_FEATURES" in read(new_c):
        report("feature/compat_features_4_14.c", True, "已存在，跳过")
    else:
        src_c = pathlib.Path(__file__).resolve().parent / "compat_features_4_14.c"
        if not src_c.is_file():
            report("feature/compat_features_4_14.c", False, "缺少 ci/compat_features_4_14.c")
        else:
            new_c.write_text(read(src_c), encoding="utf-8")
            report("feature/compat_features_4_14.c", True, "已复制")

    src = read(main_c)
    if "compat_features_4_14.c" in src:
        report("ksu_main.c: 接入 compat features", True, "已存在，跳过")
        return
    if '#include "feature/mount_hide.c"' not in src:
        report("ksu_main.c: 接入 compat features", False, "未找到 mount_hide.c include")
        return
    src = src.replace(
        '#include "feature/mount_hide.c"',
        '#include "feature/mount_hide.c"\n#include "feature/compat_features_4_14.c"',
        1,
    )
    if "ksu_mount_hide_init();" in src:
        src = src.replace(
            "ksu_mount_hide_init();",
            "ksu_mount_hide_init();\n\n    ksu_compat_features_4_14_init();",
            1,
        )
    else:
        report("ksu_main.c: compat features 初始化调用", False, "未找到 ksu_mount_hide_init()")
    write(main_c, src)
    report("ksu_main.c: 接入 compat features", True, "include + init 已插入")



def fix_forced_mask_collision():
    """extension.c 与 feature.c 被合并进同一 TU（ksu_main.c），两者都定义
    static DECLARE_BITMAP(forced_mask/forced_pending)。KSU_FEATURE_MAX 变大后
    两者位图尺寸不同，C 的 tentative definition 合并失败 -> 重定义错误。
    把 extension.c 里的名字改掉即可。"""
    path = KSU_KERNEL / "extension/extension.c"
    src = read(path)
    if "ext_forced_mask" in src:
        report("extension/extension.c: forced_mask 改名", True, "已改名，跳过")
        return
    if "forced_mask" not in src:
        report("extension/extension.c: forced_mask 改名", False, "未找到 forced_mask")
        return
    src = re.sub(r"\bforced_mask\b", "ext_forced_mask", src)
    src = re.sub(r"\bforced_pending\b", "ext_forced_pending", src)
    write(path, src)
    report("extension/extension.c: forced_mask 改名", True, "已改为 ext_forced_mask")


def fix_selinux_backup_hook():
    """在 KernelSU 应用自己的 sepolicy 规则之前调用内核侧的 stock 策略快照。"""
    path = KSU_KERNEL / "selinux/rules.c"
    src = read(path)
    if "ksu_selinux_hide_take_backup" in src:
        report("selinux/rules.c: stock policy 快照调用", True, "已存在，跳过")
        return
    anchor = ("void apply_kernelsu_rules(void)\n{\n"
              "    struct selinux_policy *pol, *old_pol;\n"
              "    struct policydb *db;\n")
    if anchor not in src:
        report("selinux/rules.c: stock policy 快照调用", False, "未找到 apply_kernelsu_rules 定义")
        return
    add = ("""
#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 10, 0) && defined(CONFIG_KSU_SUSFS)
    {
        extern void ksu_selinux_hide_take_backup(void);
        ksu_selinux_hide_take_backup();
    }
#endif
""")
    src = src.replace(anchor, anchor + add, 1)
    write(path, src)
    report("selinux/rules.c: stock policy 快照调用", True, "已插入 apply_kernelsu_rules 开头")

def main():
    if not KSU_KERNEL.is_dir():
        print("错误: 找不到 KernelSU/kernel，请在 Nova setup.sh 之后执行", file=sys.stderr)
        return 2
    fix_static_call()
    fix_kpm_guard()
    inject_shims()
    fix_uapi_version()
    add_compat_features()
    fix_forced_mask_collision()
    fix_selinux_backup_hook()

    if failures:
        print("\n失败项: " + ", ".join(failures), file=sys.stderr)
        return 1
    print("\n4.14 兼容修补完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
