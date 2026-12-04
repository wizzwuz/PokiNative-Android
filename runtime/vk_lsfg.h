#pragma once
#include <stdint.h>
#include <stddef.h>
#include <vulkan/vulkan.h>

// Lossless Scaling (LSFG 3.1 Performance) Vulkan frame generation for Android.
// Adapted from nx2androidX's gfx_vk_lsfg.c (MIT, lsfg-vk).
#ifdef __cplusplus
extern "C" {
#endif

int vk_lsfg_validate_dll(const void *data, size_t size);
int vk_lsfg_poll(uint64_t now_ns);
int vk_lsfg_available(void);
void vk_lsfg_force_repoll(void);
int vk_lsfg_prepare(VkExtent2D size, const VkOffset3D offsets[2]);
int vk_lsfg_has_history(void);
void vk_lsfg_forget(void);
void vk_lsfg_destroy(void);
void vk_lsfg_shutdown(void);
VkImage vk_lsfg_record(VkCommandBuffer cb, VkImage source, int interpolate, VkImageView *midpoint_view);
void vk_lsfg_submitted(void);

#ifdef __cplusplus
}
#endif
