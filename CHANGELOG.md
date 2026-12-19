# 更新日志

本仓库基于上游 [OPPO-Realme_kernel_4.14_MT6853](https://github.com/sanba0519/OPPO-Realme_kernel_4.14_MT6853)。
以下为本 fork 相比上游 `main` 的增量改动，按主题整理。

---

## 一、Root 管理器

- **RKSU** / **BakaSU**：延续上游，`BakaSU` 路径对齐官方 KernelSU 管理器 UAPI（6 → 7）。
- **SukiSU-Nova（builtin，kprobe 挂钩）**：新增第三种 Root 管理器
  - workflow 新增 `SU = SukiSU-Nova` 选项，拉取 `SukiSU-Nova/SukiSU-Nova@builtin`
  - `ci/nova-4.14-compat.py`（幂等，失败非零退出）完成 4.14 适配：
    * `kernel_includes.h`：`linux/static_call.h` 加 5.10 守卫
    * `kernel_compat.h`：KPM 守卫笔误 4.4 → 5.10；注入 `kvcalloc()` / `strncpy_from_user_nofault()` 兼容层
    * `uapi/supercall.h`：`KERNEL_SU_UAPI_VERSION` 6 → 7（对齐官方 KernelSU 管理器）
    * `uapi/feature.h` + `policy/feature.c`：新增 `KSU_FEATURE_AVC_SPOOF = 10003`
    * 复制 `ci/compat_features_4_14.c` 并在 `ksu_main.c` 接入，注册 `selinux_hide` / `avc_spoof` 两个特性
    * `extension/extension.c`：`forced_mask`/`forced_pending` 改名 `ext_forced_mask`/`ext_forced_pending`
      （与 `feature.c` 同 TU 位图尺寸冲突）
    * `selinux/rules.c`：`apply_kernelsu_rules()` 开头调用 stock 策略快照
  - SUSFS 场景下应用 `susfs_inline_hook_patches.sh`（JackA1ltman）提供内核侧调用点，
    并修正 2 处 Nova 符号差异：`ksu_su_compat_enabled` 为 `bool`、`ksu_handle_sys_read` 为 3 参数
  - 构建身份：`KBUILD_BUILD_HOST=localhost`、`KBUILD_BUILD_USER=builder`、
    `CONFIG_LOCALVERSION=""` → `uname -r` 为 `4.14.186-by-sanba`

---

## 二、SELinux 隐藏（4.14 适配，`Patches/selinux-hide-4.14.patch`）

「备份 policydb」方案：在 KSU 注入规则前快照 stock 策略，只对 app 进程（uid ≥ 10000）过滤查询，
**不修改 `security_context_to_sid`**（避免影响 ksud 域转换/root）：

- `security/selinux/ss/services.c`
  - `ksu_selinux_hide_take_backup()`：`security_read_policy()` 序列化保存 stock policydb，
    并记录 stock 类型数量 `p_types.nprim`
  - `ksu_selinux_ctx_is_ksu_added()`：上下文 type 是否 KSU 新增（`type > stock nprim`，读锁保护）
- `security/selinux/selinuxfs.c`（app uid 且 `selinux_hide` 开启时）
  - `access` / `create` / `relabel` / `member` / `validatetrans`：涉及 KSU 新增类型的查询 → `-EINVAL`
  - `access`：`system_server → system_server` 的 av 清零（隐藏 execmem 等特权）
  - `context` 节点：KSU 新增类型上下文 → `-EINVAL`
  - `policy` 节点：返回 stock policydb 备份
  - `enforce` 节点：对 app 隐藏 permissive 状态
- `security/selinux/hooks.c`
  - `selinux_setprocattr`：app 写 `/proc/self/attr/*` 的 KSU 新增类型上下文 → `-EINVAL`
    （内核内部 `transive_to_domain` 不经过这里，root 不受影响）
- 特性开关：管理器 `selinux_hide` 开关（`ksu_selinux_hide_compat_enabled`，默认开）
- AVC 日志欺骗：`avc_spoof` 开关直接控制 SUSFS 的 `susfs_is_avc_log_spoofing_enabled`（id 10003）

> 曾经尝试过在 `security_context_to_sid` 里做全局过滤（方案 B），会拦掉 ksud 提权时的
> `u:r:ksu:s0` 域转换导致管理器拿不到 root，已回退并改为上述 selinuxfs 层过滤。

---

## 三、SUSFS

- 升级到 **v2.4.0**（仓库内 vendored：`Patches/susfs_patch_to_4.14.patch`，182 KB，21 个文件）
  - 基底：`momo54181/android_kernel_oplus_mt6853@abe067797`
  - 额外移植 2 个 OPPO 树适配 hunk：
    * `fs/notify/fdinfo.c`：老 inotify API
    * `kernel/sys.c`：uname spoof 锚点
  - workflow 读取仓库内补丁，不再构建时下载外部文件
- 4.14 manual hook 场景：BakaSU 走官方 `kernel-4.14.patch`，Nova 走 inline hook 脚本

---

## 四、DroidSpaces

- 配置清单对齐官方 `Documentation/Kernel-Configuration.md`：
  补齐 IPv6 NAT66 / MACVLAN / BLK_DEV_LOOP / FUSE_FS / CPUSETS / CFS_BANDWIDTH /
  CGROUP_CPUACCT / MEMCG_SWAP(_ENABLED) / NF_CT_NETLINK 等，删除 4.14 不存在的 5 个符号
- 官方补丁以守卫式应用（`Patches/droidspaces/`）：
  `01.fix_kernel_panic_in_xt_qtaguid.patch`、`02.fix_restore_cgroup_file_prefix.patch`
- workflow 输入 `DroidSpace` 默认 `false`（按需开启）

---

## 五、传感器 vendor 消毒（过 Miscellaneous Check 5）

风控 SDK 统计 vendor 含 `AOSP` 的传感器数量（>3 判定模拟器），内核 + 用户态双层封堵：

- **内核侧**（`52ba5be29`）
  - 新增 `drivers/misc/mediatek/sensor/2.0/sensor_vendor_sanitize.h`
  - `mtk_nanohub.c` / `sensorhub/sensor_list.c` 透传点消毒
  - vendor 含 `aosp`（大小写不敏感）一律等长改写为 `mtk`
- **用户态脚本 `sensor_vendor_fix.sh`**（`c9d853db3`）
  - 把 `libsensorservice.so` 里的 `AOSP` 等长改写为 `MTK!`，模块方式 systemless 挂载
  - 子命令：`apply` / `status` / `restore`

---

## 六、CI / 构建

- AOSP GCC 下载改为显式重试循环（wget 不重试 HTTP 503）
- 仓库内补丁（SUSFS / SELinux 隐藏）统一 `patch -p1`
- SELinux 隐藏补丁仅在 Nova + SUSFS 场景应用（`ksu_selinux_hide_compat_enabled`
  由 Nova 的 `compat_features_4_14.c` 提供）

---

## 完整提交对照（近期）

| 提交 | 说明 |
|---|---|
| `24cc23a53` | Revert：恢复 UAPI 7（6→7） |
| `3efa2e90b` | （已回退）保持 Nova 原生 UAPI 6 |
| `39f08e7d5` | selinux-hide：补 `/sys/fs/selinux/validatetrans` 过滤 |
| `71a01b8ef` | 4.14 SELinux 隐藏：stock policydb 备份 + selinuxfs 查询过滤 |
| `0674e1605` | Revert：撤回破坏 root 的 SELinux 策略过滤；DroidSpace 默认关闭 |
| `8e6417393` | 隐藏 SELinux 策略痕迹（方案 B，已回退部分）；uname 修正 |
| `dd0a86e58` | avc_spoof 特性 id 改为 10003 |
| `bf8127ca0` | 4.14 注册 selinux_hide + avc_spoof 特性 |
| `854f61296` | app 隐藏 permissive 状态 + Nova UAPI 7 |
| `bcddf7f97` | BakaSU UAPI 6 → 7 |
| `d72559d7e` | CI：AOSP GCC 下载重试循环 |
| `b562aa92c` | DroidSpace 配置对齐 + 守卫式补丁 |
| `9440d8e99` | Merge：SukiSU-Nova 支持（builtin）+ 4.14 兼容 |
| `0a00f572b` | Nova 4.14 兼容修补移入 `ci/nova-4.14-compat.py` |
| `98b5cc1a3` | Nova + SUSFS inline hooks + 2 处符号修正 |
| `34f5f784d` | Nova 4.14 兼容层（kvcalloc / strncpy_from_user_nofault） |
| `e6981405f` | Nova：KPM 守卫 4.4 → 5.10 |
| `c61e3194d` | Nova：`static_call.h` 5.10 守卫 |
| `da2aa030b` | CI：新增 SukiSU-Nova 选项 |
| `4f548109a` | SUSFS v2.4.0 vendored 补丁 |
| `52ba5be29` | 内核侧传感器 vendor 消毒 |
| `c9d853db3` | `sensor_vendor_fix.sh` |
| `1f1f3ee07` / `7aa6519e4` | 文档：传感器修复 / 刷入后教程（教程已删） |

---

## 当前特性

- SUSFS **v2.4.0**（仓库内 vendored 适配版）
- SELinux 隐藏（4.14：stock policydb 备份 + 查询过滤 + permissive 伪装）+ AVC 日志欺骗
- 传感器 vendor 双层消毒（内核 + 用户态模块）
- RKSU / BakaSU / **SukiSU-Nova** 三条 Root 路线
- DroidSpaces（配置对齐官方文档）、NoMount、BBR、Cirno 墓碑等创意工坊功能
- UAPI 7（对齐官方 KernelSU 管理器）、`4.14.186-by-sanba`
