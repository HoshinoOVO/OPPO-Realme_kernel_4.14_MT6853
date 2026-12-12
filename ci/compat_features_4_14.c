/*
 * 4.14 补充特性（KSU_4_14_COMPAT_FEATURES）
 *
 * 官方 KernelSU 管理器通过 feature API 按名字查询特性：
 *   - "selinux_hide" : 4.14 上 Nova 的原生实现被 >=5.10 守卫排除
 *   - "avc_spoof"    : Nova 从未提供，由 SUSFS 的 static key 提供实现
 *
 * 这里注册两个 handler，让管理器的开关可用：
 *   selinux_hide -> 控制 security/selinux/selinuxfs.c 的 enforce 伪装
 *   avc_spoof    -> 直接开关 SUSFS 的 susfs_is_avc_log_spoofing_enabled
 *
 * 该文件由 ci/nova-4.14-compat.py 复制到 KernelSU/kernel/feature/ 并在
 * ksu_main.c 中 include。
 */
#include <linux/static_key.h>

#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 10, 0)
bool ksu_selinux_hide_compat_enabled __read_mostly = true;

static int selinux_hide_compat_get(u64 *value)
{
	*value = ksu_selinux_hide_compat_enabled ? 1 : 0;
	return 0;
}

static int selinux_hide_compat_set(u64 value)
{
	ksu_selinux_hide_compat_enabled = !!value;
	pr_info("selinux_hide_compat: %s\n",
		ksu_selinux_hide_compat_enabled ? "on" : "off");
	return 0;
}

static const struct ksu_feature_handler selinux_hide_compat_handler = {
	.feature_id = KSU_FEATURE_SELINUX_HIDE,
	.name = "selinux_hide",
	.get_handler = selinux_hide_compat_get,
	.set_handler = selinux_hide_compat_set,
};
#endif /* < 5.10 */

#ifdef CONFIG_KSU_SUSFS
extern struct static_key_false susfs_is_avc_log_spoofing_enabled;

static int avc_spoof_get(u64 *value)
{
	*value = static_key_enabled(&susfs_is_avc_log_spoofing_enabled) ? 1 : 0;
	return 0;
}

static int avc_spoof_set(u64 value)
{
	if (value)
		static_branch_enable(&susfs_is_avc_log_spoofing_enabled);
	else
		static_branch_disable(&susfs_is_avc_log_spoofing_enabled);
	pr_info("avc_spoof: %s\n", value ? "on" : "off");
	return 0;
}

static const struct ksu_feature_handler avc_spoof_handler = {
	.feature_id = KSU_FEATURE_AVC_SPOOF,
	.name = "avc_spoof",
	.get_handler = avc_spoof_get,
	.set_handler = avc_spoof_set,
};
#endif /* CONFIG_KSU_SUSFS */

void ksu_compat_features_4_14_init(void)
{
#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 10, 0)
	if (ksu_register_feature_handler(&selinux_hide_compat_handler))
		pr_err("compat_features: failed to register selinux_hide\n");
#endif
#ifdef CONFIG_KSU_SUSFS
	if (ksu_register_feature_handler(&avc_spoof_handler))
		pr_err("compat_features: failed to register avc_spoof\n");
#endif
}
