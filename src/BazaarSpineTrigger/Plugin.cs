using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Text.RegularExpressions;
using System.Threading;
using BepInEx;
using HarmonyLib;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace BazaarSpineTrigger
{
    [BepInPlugin(PluginGuid, PluginName, PluginVersion)]
    public sealed class Plugin : BaseUnityPlugin
    {
        public const string PluginGuid = "bazaar-skin-lite.spine-pvp-trigger";
        public const string PluginName = "Bazaar Spine PvP Trigger";
        public const string PluginVersion = "1.8.3";

        internal static BepInEx.Logging.ManualLogSource Log;
        internal static Plugin Instance;

        private Harmony _harmony;
        private Behaviour _fallbackAudioListener;
        private bool _loggedFallbackAudioListener;
        private float _nextAudioListenerCheck;
        private float _nextConfigHotReloadCheck;
        private float _nextPortraitScanCheck;
        private int _appliedConfigGeneration;

        private void Awake()
        {
            Instance = this;
            Log = Logger;
            TriggerConfig.ReloadIfNeeded(true);
            _appliedConfigGeneration = TriggerConfig.Generation;
            AnimatedPortraitHelper.PreheatAsync();
            SceneManager.sceneLoaded += OnSceneLoaded;
            EnsureAudioListener();

            _harmony = new Harmony(PluginGuid);
            try
            {
                _harmony.PatchAll(typeof(Plugin).Assembly);
                Logger.LogInfo(
                    "BazaarSpineTrigger v" + PluginVersion + " ready (" + TriggerConfig.RuleCount +
                    " PvP rule(s), " + TriggerConfig.SceneRuleCount +
                    " scene rule(s), " + TriggerConfig.PortraitAnimRuleCount +
                    " portrait anim(s), " + TriggerConfig.LivePortraitRuleCount +
                    " live portrait(s), autoNormalize=" + TriggerConfig.AutoNormalizeScenes +
                    ", livePortrait=" + TriggerConfig.LivePortraitEnabled +
                    ", pvpPlayerOnly=" + TriggerConfig.PvpPlayerOnly + ").");
            }
            catch (Exception ex)
            {
                Logger.LogWarning("BazaarSpineTrigger patch failed: " + ex.Message);
            }
        }

        private void Start()
        {
            EnsureAudioListener();
        }

        private void Update()
        {
            if (Time.unscaledTime >= _nextAudioListenerCheck)
            {
                _nextAudioListenerCheck = Time.unscaledTime + 2.0f;
                EnsureAudioListener();
            }
            if (Time.unscaledTime >= _nextConfigHotReloadCheck)
            {
                _nextConfigHotReloadCheck = Time.unscaledTime + 0.75f;
                TriggerConfig.ReloadIfNeeded(true);
                int currentGen = TriggerConfig.Generation;
                if (currentGen != _appliedConfigGeneration)
                {
                    _appliedConfigGeneration = currentGen;
                    ScenePlacementHelper.ReapplyAllLive();
                    LiveSpinePortraitHelper.ReapplyAllLive();
                    AnimatedPortraitHelper.PreheatAsync();
                }
            }
            if (AnimatedPortraitHelper.ShouldScan && Time.unscaledTime >= _nextPortraitScanCheck)
            {
                _nextPortraitScanCheck = Time.unscaledTime + 0.35f;
                AnimatedPortraitHelper.ScanAndAttach();
            }
        }

        private void OnSceneLoaded(Scene scene, LoadSceneMode mode)
        {
            AnimatedPortraitHelper.OnSceneLoaded();
            EnsureAudioListener();
        }

        private void OnDestroy()
        {
            SceneManager.sceneLoaded -= OnSceneLoaded;
            LiveSpinePortraitHelper.ClearAll();
            AnimatedPortraitHelper.ClearAll();
            SpineAnimationHelper.ClearCache();
            if (_harmony != null)
            {
                _harmony.UnpatchSelf();
            }
        }

        internal void EnsureAudioListener()
        {
            try
            {
                Type listenerType = AccessTools.TypeByName("UnityEngine.AudioListener");
                if (listenerType == null)
                {
                    return;
                }

                bool otherActiveListener = false;
                UnityEngine.Object[] all = UnityObjectHelper.FindSceneObjects(listenerType);
                if (all != null)
                {
                    foreach (UnityEngine.Object obj in all)
                    {
                        Behaviour b = obj as Behaviour;
                        if (b == null || ReferenceEquals(b, _fallbackAudioListener))
                        {
                            continue;
                        }
                        if (b.enabled && b.gameObject != null && b.gameObject.activeInHierarchy)
                        {
                            otherActiveListener = true;
                            break;
                        }
                    }
                }

                if (otherActiveListener)
                {
                    if (_fallbackAudioListener != null && _fallbackAudioListener.enabled)
                    {
                        _fallbackAudioListener.enabled = false;
                    }
                    return;
                }

                if (_fallbackAudioListener == null)
                {
                    _fallbackAudioListener = gameObject.GetComponent(listenerType) as Behaviour;
                    if (_fallbackAudioListener == null)
                    {
                        _fallbackAudioListener = gameObject.AddComponent(listenerType) as Behaviour;
                    }
                }
                if (_fallbackAudioListener != null && !_fallbackAudioListener.enabled)
                {
                    _fallbackAudioListener.enabled = true;
                }

                // Ensure global Unity AudioListener is unpaused and audible
                PropertyInfo pauseProp = AccessTools.Property(listenerType, "pause");
                if (pauseProp != null && pauseProp.CanWrite)
                {
                    object paused = pauseProp.GetValue(null, null);
                    if (paused is bool && (bool)paused)
                    {
                        pauseProp.SetValue(null, false, null);
                    }
                }
                PropertyInfo volProp = AccessTools.Property(listenerType, "volume");
                if (volProp != null && volProp.CanWrite)
                {
                    object volObj = volProp.GetValue(null, null);
                    if (volObj is float && (float)volObj <= 0.001f)
                    {
                        volProp.SetValue(null, 1.0f, null);
                    }
                }

                if (!_loggedFallbackAudioListener && _fallbackAudioListener != null && _fallbackAudioListener.enabled)
                {
                    _loggedFallbackAudioListener = true;
                    Logger.LogInfo(
                        "Enabled fallback Unity AudioListener so custom skin AudioSource voices are audible.");
                }
            }
            catch (Exception ex)
            {
                if (!_loggedFallbackAudioListener)
                {
                    _loggedFallbackAudioListener = true;
                    Logger.LogWarning("AudioListener guard failed: " + ex.Message);
                }
            }
        }

        internal static void RunDelayed(IEnumerator routine)
        {
            if (Instance != null && routine != null)
            {
                Instance.StartCoroutine(routine);
            }
        }
    }


    internal static class UnityObjectHelper
    {
        private static bool _resolved;
        private static MethodInfo _findByTypeMethod;
        private static object _sortModeNone;
        private static MethodInfo _findLegacyMethod;

        private static void EnsureResolved()
        {
            if (_resolved)
            {
                return;
            }
            _resolved = true;
            try
            {
                Type sortModeType = AccessTools.TypeByName("UnityEngine.FindObjectsSortMode");
                if (sortModeType != null)
                {
                    _findByTypeMethod = AccessTools.Method(
                        typeof(UnityEngine.Object),
                        "FindObjectsByType",
                        new[] { typeof(Type), sortModeType });
                    if (_findByTypeMethod != null)
                    {
                        _sortModeNone = Enum.ToObject(sortModeType, 0);
                    }
                }
            }
            catch
            {
                _findByTypeMethod = null;
            }

            if (_findByTypeMethod == null)
            {
                _findLegacyMethod = AccessTools.Method(
                    typeof(UnityEngine.Object),
                    "FindObjectsOfType",
                    new[] { typeof(Type) });
            }
        }

        public static UnityEngine.Object[] FindSceneObjects(Type targetType)
        {
            if (targetType == null)
            {
                return null;
            }
            EnsureResolved();
            try
            {
                if (_findByTypeMethod != null)
                {
                    return _findByTypeMethod.Invoke(null, new object[] { targetType, _sortModeNone }) as UnityEngine.Object[];
                }
                if (_findLegacyMethod != null)
                {
                    return _findLegacyMethod.Invoke(null, new object[] { targetType }) as UnityEngine.Object[];
                }
            }
            catch
            {
            }
            return null;
        }
    }

}
