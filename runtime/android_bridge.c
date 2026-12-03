#include "android_bridge.h"

#ifdef __ANDROID__
#include <SDL3/SDL.h>
#include <jni.h>
#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cfg.h"
#include "vk_lsfg.h"

static void call_activity_void(const char *name, const char *sig) {
    JNIEnv *env = (JNIEnv *)SDL_GetAndroidJNIEnv();
    jobject act = (jobject)SDL_GetAndroidActivity();
    if (!env || !act) return;
    jclass cls = (*env)->GetObjectClass(env, act);
    jmethodID mid = cls ? (*env)->GetMethodID(env, cls, name, sig) : NULL;
    if (mid) (*env)->CallVoidMethod(env, act, mid);
    if ((*env)->ExceptionCheck(env)) (*env)->ExceptionClear(env);
    if (cls) (*env)->DeleteLocalRef(env, cls);
    (*env)->DeleteLocalRef(env, act);
}

int android_bridge_available(void) {
    return SDL_GetAndroidActivity() != NULL;
}

void android_open_lossless_picker(void) { call_activity_void("openLossless", "()V"); }
void android_open_driver_picker(void)   { call_activity_void("openDriver", "()V"); }
void android_export_save(void)          { call_activity_void("exportSave", "()V"); }
void android_import_save(void)          { call_activity_void("importSave", "()V"); }
void android_open_audio_picker(void)    { call_activity_void("openAudioOutput", "()V"); }
void android_tap_haptic(void)           { call_activity_void("tapHaptic", "()V"); }

void android_set_gpu_turbo(int on) {
    JNIEnv *env = (JNIEnv *)SDL_GetAndroidJNIEnv();
    jobject act = (jobject)SDL_GetAndroidActivity();
    if (!env || !act) return;
    jclass cls = (*env)->GetObjectClass(env, act);
    jmethodID mid = cls ? (*env)->GetMethodID(env, cls, "setGpuTurbo", "(Z)V") : NULL;
    if (mid) (*env)->CallVoidMethod(env, act, mid, on ? JNI_TRUE : JNI_FALSE);
    if ((*env)->ExceptionCheck(env)) (*env)->ExceptionClear(env);
    if (cls) (*env)->DeleteLocalRef(env, cls);
    (*env)->DeleteLocalRef(env, act);
}

int android_battery_pct(void) {
    FILE *f = fopen("/sys/class/power_supply/battery/capacity", "r");
    if (f) {
        int v = -1;
        if (fscanf(f, "%d", &v) != 1) v = -1;
        fclose(f);
        if (v >= 0 && v <= 100) return v;
    }
    JNIEnv *env = (JNIEnv *)SDL_GetAndroidJNIEnv();
    jobject act = (jobject)SDL_GetAndroidActivity();
    if (!env || !act) return -1;
    jclass cls = (*env)->GetObjectClass(env, act);
    jmethodID mid = cls ? (*env)->GetMethodID(env, cls, "getBatteryPct", "()I") : NULL;
    int pct = mid ? (int)(*env)->CallIntMethod(env, act, mid) : -1;
    if ((*env)->ExceptionCheck(env)) { (*env)->ExceptionClear(env); pct = -1; }
    if (cls) (*env)->DeleteLocalRef(env, cls);
    (*env)->DeleteLocalRef(env, act);
    return pct;
}

int android_soc_temp_c(void) {
    DIR *d = opendir("/sys/class/thermal");
    if (!d) return -1;
    int best = -1;
    struct dirent *de;
    while ((de = readdir(d)) != NULL) {
        if (strncmp(de->d_name, "thermal_zone", 12) != 0) continue;
        char tp[128], typ[64] = "";
        snprintf(tp, sizeof tp, "/sys/class/thermal/%s/type", de->d_name);
        FILE *ft = fopen(tp, "r");
        if (ft) {
            if (!fgets(typ, sizeof typ, ft)) typ[0] = 0;
            fclose(ft);
        }
        if (strstr(typ, "soc") || strstr(typ, "cpu") || strstr(typ, "gpu") || strstr(typ, "tsens")) {
            snprintf(tp, sizeof tp, "/sys/class/thermal/%s/temp", de->d_name);
            FILE *fv = fopen(tp, "r");
            if (fv) {
                long raw = 0;
                if (fscanf(fv, "%ld", &raw) == 1) {
                    int c = raw > 1000 ? (int)(raw / 1000) : (int)raw;
                    if (c > 0 && c < 130 && c > best) best = c;
                }
                fclose(fv);
            }
        }
    }
    closedir(d);
    return best;
}

JNIEXPORT jboolean JNICALL Java_org_pokinative_bridge_PokiBridge_validLossless(JNIEnv *e, jclass cls, jbyteArray bytes) {
    (void)cls;
    if (!bytes) return JNI_FALSE;
    jsize n = (*e)->GetArrayLength(e, bytes);
    if (n <= 0) return JNI_FALSE;
    jbyte *data = (*e)->GetByteArrayElements(e, bytes, NULL);
    if (!data) return JNI_FALSE;
    int ok = vk_lsfg_validate_dll(data, (size_t)n);
    (*e)->ReleaseByteArrayElements(e, bytes, data, JNI_ABORT);
    return ok ? JNI_TRUE : JNI_FALSE;
}

JNIEXPORT void JNICALL Java_org_pokinative_bridge_PokiBridge_losslessImported(JNIEnv *e, jclass cls) {
    (void)e; (void)cls;
    vk_lsfg_force_repoll();
}

JNIEXPORT void JNICALL Java_org_pokinative_bridge_PokiBridge_driverImported(JNIEnv *e, jclass cls, jstring jpath) {
    (void)cls;
    if (!jpath) return;
    const char *p = (*e)->GetStringUTFChars(e, jpath, NULL);
    if (p && *p) {
        cfg_set("TOTK_VK_DRIVER", p);
        cfg_save();
    }
    if (p) (*e)->ReleaseStringUTFChars(e, jpath, p);
}

#else
int  android_bridge_available(void) { return 0; }
void android_open_lossless_picker(void) {}
void android_open_driver_picker(void) {}
void android_export_save(void) {}
void android_import_save(void) {}
void android_open_audio_picker(void) {}
void android_set_gpu_turbo(int on) { (void)on; }
void android_tap_haptic(void) {}
int  android_battery_pct(void) { return -1; }
int  android_soc_temp_c(void) { return -1; }
#endif
