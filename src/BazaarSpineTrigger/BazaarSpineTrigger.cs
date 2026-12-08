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
        public const string PluginVersion = "1.6.2";

        internal static BepInEx.Logging.ManualLogSource Log;
        internal static Plugin Instance;

        private Harmony _harmony;
        private Behaviour _fallbackAudioListener;
        private bool _loggedFallbackAudioListener;
        private float _nextAudioListenerCheck;
        private float _nextConfigHotReloadCheck;
        private float _nextPortraitScanCheck;

        private void Awake()
        {
            Instance = this;
            Log = Logger;
            TriggerConfig.ReloadIfNeeded();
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
                    " portrait anim(s), autoNormalize=" + TriggerConfig.AutoNormalizeScenes +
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
                if (TriggerConfig.ReloadIfNeeded())
                {
                    ScenePlacementHelper.ReapplyAllLive();
                    AnimatedPortraitHelper.PreheatAsync();
                }
            }
            if (AnimatedPortraitHelper.HasRegisteredSprites && Time.unscaledTime >= _nextPortraitScanCheck)
            {
                _nextPortraitScanCheck = Time.unscaledTime + 0.30f;
                AnimatedPortraitHelper.ScanAndAttach();
            }
        }

        private void OnSceneLoaded(Scene scene, LoadSceneMode mode)
        {
            EnsureAudioListener();
        }

        private void OnDestroy()
        {
            SceneManager.sceneLoaded -= OnSceneLoaded;
            AnimatedPortraitHelper.ClearAll();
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

    internal struct ScenePlacementRule
    {
        public float OffsetX;
        public float OffsetY;
        public float ScaleMultiplier;

        public static ScenePlacementRule Identity
        {
            get
            {
                ScenePlacementRule r;
                r.OffsetX = 0f;
                r.OffsetY = 0f;
                r.ScaleMultiplier = 1f;
                return r;
            }
        }
    }

    internal struct PortraitAnimRule
    {
        public string FilePath;
        public int Cols;
        public int Rows;
        public int FrameCount;
        public float Fps;
    }

    internal static class TriggerConfig
    {
        private static readonly object Sync = new object();
        private static readonly Dictionary<string, string> Rules =
            new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        private static readonly Dictionary<string, ScenePlacementRule> SceneRules =
            new Dictionary<string, ScenePlacementRule>(StringComparer.OrdinalIgnoreCase);
        private static readonly Dictionary<string, PortraitAnimRule> PortraitAnimRules =
            new Dictionary<string, PortraitAnimRule>(StringComparer.OrdinalIgnoreCase);
        private static readonly HashSet<string> ActivePrefixes =
            new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        private static DateTime _lastWriteUtc = DateTime.MinValue;
        private static bool _loadedOnce;
        private static bool _pvpPlayerOnly;
        private static bool _autoNormalizeScenes = true;
        private static string _origDir = string.Empty;

        public static int RuleCount
        {
            get
            {
                lock (Sync)
                {
                    return Rules.Count;
                }
            }
        }

        public static int SceneRuleCount
        {
            get
            {
                lock (Sync)
                {
                    return SceneRules.Count;
                }
            }
        }

        public static int PortraitAnimRuleCount
        {
            get
            {
                lock (Sync)
                {
                    return PortraitAnimRules.Count;
                }
            }
        }

        public static bool PvpPlayerOnly
        {
            get
            {
                ReloadIfNeeded();
                lock (Sync)
                {
                    return _pvpPlayerOnly;
                }
            }
        }

        public static bool AutoNormalizeScenes
        {
            get
            {
                ReloadIfNeeded();
                lock (Sync)
                {
                    return _autoNormalizeScenes;
                }
            }
        }

        public static string OrigDir
        {
            get
            {
                ReloadIfNeeded();
                lock (Sync)
                {
                    return _origDir;
                }
            }
        }

        public static bool HasAnyFeatureEnabled()
        {
            ReloadIfNeeded();
            lock (Sync)
            {
                return Rules.Count > 0 ||
                    _pvpPlayerOnly ||
                    SceneRules.Count > 0 ||
                    PortraitAnimRules.Count > 0 ||
                    (_autoNormalizeScenes && ActivePrefixes.Count > 0);
            }
        }

        public static bool IsManagedPrefix(string prefix)
        {
            if (string.IsNullOrEmpty(prefix))
            {
                return false;
            }
            ReloadIfNeeded();
            string norm = NormalizePrefix(prefix);
            lock (Sync)
            {
                if (ActivePrefixes.Contains(norm) || Rules.ContainsKey(norm))
                {
                    return true;
                }
                string needle = norm + "|";
                foreach (string key in SceneRules.Keys)
                {
                    if (key.StartsWith(needle, StringComparison.OrdinalIgnoreCase))
                    {
                        return true;
                    }
                }
            }
            return false;
        }

        public static bool TryGetSceneRule(string prefix, string sceneName, out ScenePlacementRule rule)
        {
            rule = ScenePlacementRule.Identity;
            if (string.IsNullOrEmpty(prefix) || string.IsNullOrEmpty(sceneName))
            {
                return false;
            }
            ReloadIfNeeded();
            string norm = NormalizePrefix(prefix);
            string composite = norm + "|" + sceneName.Trim();
            lock (Sync)
            {
                if (SceneRules.TryGetValue(composite, out rule))
                {
                    return true;
                }
            }
            return false;
        }

        public static List<string> GetAllPortraitAnimPaths()
        {
            ReloadIfNeeded();
            List<string> paths = new List<string>();
            HashSet<string> seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            lock (Sync)
            {
                foreach (PortraitAnimRule rule in PortraitAnimRules.Values)
                {
                    if (!string.IsNullOrEmpty(rule.FilePath) && seen.Add(rule.FilePath))
                    {
                        paths.Add(rule.FilePath);
                    }
                }
            }
            return paths;
        }

        public static bool TryGetPortraitAnim(string skinAssetName, out PortraitAnimRule rule)
        {
            rule = default(PortraitAnimRule);
            if (string.IsNullOrEmpty(skinAssetName))
            {
                return false;
            }
            ReloadIfNeeded();
            string norm = NormalizeSkinPrefix(skinAssetName);
            lock (Sync)
            {
                if (PortraitAnimRules.TryGetValue(norm, out rule))
                {
                    return !string.IsNullOrEmpty(rule.FilePath);
                }
                foreach (KeyValuePair<string, PortraitAnimRule> kv in PortraitAnimRules)
                {
                    if (skinAssetName.IndexOf(kv.Key, StringComparison.OrdinalIgnoreCase) >= 0)
                    {
                        rule = kv.Value;
                        return !string.IsNullOrEmpty(rule.FilePath);
                    }
                }
            }
            return false;
        }

        private static bool TryParsePortraitAnimValue(string val, out PortraitAnimRule rule)
        {
            rule = default(PortraitAnimRule);
            if (string.IsNullOrEmpty(val))
            {
                return false;
            }
            string[] parts = val.Split('|');
            if (parts.Length < 5)
            {
                return false;
            }
            string filePath = parts[0].Trim();
            int cols;
            int rows;
            int frames;
            float fps;
            if (string.IsNullOrEmpty(filePath) ||
                !int.TryParse(parts[1].Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out cols) ||
                !int.TryParse(parts[2].Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out rows) ||
                !int.TryParse(parts[3].Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out frames) ||
                !float.TryParse(parts[4].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out fps))
            {
                return false;
            }
            if (cols <= 0 || rows <= 0 || frames <= 0 || frames > cols * rows || fps <= 0.1f || fps > 120f)
            {
                return false;
            }
            rule.FilePath = filePath;
            rule.Cols = cols;
            rule.Rows = rows;
            rule.FrameCount = frames;
            rule.Fps = fps;
            return true;
        }

        public static string NormalizeSkinPrefix(string name)
        {
            string p = NormalizePrefix(name);
            string[] suffixes = { "_SkinAssetData", "_SkinData" };
            foreach (string sfx in suffixes)
            {
                if (p.EndsWith(sfx, StringComparison.OrdinalIgnoreCase))
                {
                    p = p.Substring(0, p.Length - sfx.Length);
                }
            }
            return p;
        }

        public static string ConfigFilePath()
        {
            return Path.Combine(Paths.ConfigPath, "bazaar-spine-triggers.cfg");
        }

        private static bool ParseBool(string val, bool fallback)
        {
            if (string.IsNullOrEmpty(val))
            {
                return fallback;
            }
            if (val == "1" || string.Equals(val, "true", StringComparison.OrdinalIgnoreCase))
            {
                return true;
            }
            if (val == "0" || string.Equals(val, "false", StringComparison.OrdinalIgnoreCase))
            {
                return false;
            }
            return fallback;
        }

        private static bool TryParseSceneRuleValue(string val, out ScenePlacementRule rule)
        {
            rule = ScenePlacementRule.Identity;
            if (string.IsNullOrEmpty(val))
            {
                return false;
            }
            string[] parts = val.Split(',');
            if (parts.Length < 3)
            {
                return false;
            }
            float dx;
            float dy;
            float sc;
            if (!float.TryParse(parts[0].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out dx) ||
                !float.TryParse(parts[1].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out dy) ||
                !float.TryParse(parts[2].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out sc))
            {
                return false;
            }
            if (float.IsNaN(dx) || float.IsInfinity(dx) ||
                float.IsNaN(dy) || float.IsInfinity(dy) ||
                float.IsNaN(sc) || float.IsInfinity(sc))
            {
                return false;
            }
            dx = Math.Max(-500f, Math.Min(500f, dx));
            dy = Math.Max(-500f, Math.Min(500f, dy));
            sc = Math.Max(0.15f, Math.Min(3.5f, sc));
            rule.OffsetX = dx;
            rule.OffsetY = dy;
            rule.ScaleMultiplier = sc;
            return true;
        }

        public static bool ReloadIfNeeded()
        {
            string path = ConfigFilePath();
            lock (Sync)
            {
                if (!File.Exists(path))
                {
                    bool hadData = _loadedOnce &&
                        (Rules.Count > 0 || SceneRules.Count > 0 || PortraitAnimRules.Count > 0 || ActivePrefixes.Count > 0 || _pvpPlayerOnly);
                    if (_loadedOnce)
                    {
                        Rules.Clear();
                        SceneRules.Clear();
                        PortraitAnimRules.Clear();
                        ActivePrefixes.Clear();
                        _pvpPlayerOnly = false;
                        _autoNormalizeScenes = true;
                        _origDir = string.Empty;
                    }
                    _loadedOnce = true;
                    _lastWriteUtc = DateTime.MinValue;
                    return hadData;
                }

                DateTime writeUtc = File.GetLastWriteTimeUtc(path);
                if (_loadedOnce && writeUtc == _lastWriteUtc)
                {
                    return false;
                }

                bool wasLoaded = _loadedOnce;
                Rules.Clear();
                SceneRules.Clear();
                PortraitAnimRules.Clear();
                ActivePrefixes.Clear();
                _pvpPlayerOnly = false;
                _autoNormalizeScenes = true;
                _origDir = string.Empty;
                try
                {
                    string[] lines = File.ReadAllLines(path);
                    foreach (string raw in lines)
                    {
                        if (string.IsNullOrEmpty(raw))
                        {
                            continue;
                        }
                        string line = raw.Trim();
                        if (line.Length == 0 || line[0] == '#' || line[0] == ';')
                        {
                            continue;
                        }
                        int eq = line.IndexOf('=');
                        if (eq <= 0)
                        {
                            continue;
                        }
                        string key = line.Substring(0, eq).Trim();
                        string val = line.Substring(eq + 1).Trim();
                        if (string.Equals(key, "@pvp_player_only", StringComparison.OrdinalIgnoreCase))
                        {
                            _pvpPlayerOnly = ParseBool(val, false);
                        }
                        else if (string.Equals(key, "@scene_auto_normalize", StringComparison.OrdinalIgnoreCase))
                        {
                            _autoNormalizeScenes = ParseBool(val, true);
                        }
                        else if (string.Equals(key, "@active_prefixes", StringComparison.OrdinalIgnoreCase))
                        {
                            string[] prefixes = val.Split(new[] { ',', ';', '|' }, StringSplitOptions.RemoveEmptyEntries);
                            foreach (string p in prefixes)
                            {
                                string np = NormalizePrefix(p);
                                if (np.Length > 0)
                                {
                                    ActivePrefixes.Add(np);
                                }
                            }
                        }
                        else if (string.Equals(key, "@orig_dir", StringComparison.OrdinalIgnoreCase))
                        {
                            _origDir = val;
                        }
                        else if (key.StartsWith("@scene.", StringComparison.OrdinalIgnoreCase))
                        {
                            string rest = key.Substring("@scene.".Length);
                            int dot = rest.LastIndexOf('.');
                            if (dot > 0 && dot < rest.Length - 1)
                            {
                                string pfx = NormalizePrefix(rest.Substring(0, dot));
                                string scn = rest.Substring(dot + 1).Trim();
                                ScenePlacementRule parsed;
                                if (pfx.Length > 0 && scn.Length > 0 && TryParseSceneRuleValue(val, out parsed))
                                {
                                    SceneRules[pfx + "|" + scn] = parsed;
                                    ActivePrefixes.Add(pfx);
                                }
                            }
                        }
                        else if (key.StartsWith("@portrait_anim.", StringComparison.OrdinalIgnoreCase))
                        {
                            string pfx = NormalizeSkinPrefix(key.Substring("@portrait_anim.".Length));
                            PortraitAnimRule prule;
                            if (pfx.Length > 0 && TryParsePortraitAnimValue(val, out prule))
                            {
                                PortraitAnimRules[pfx] = prule;
                            }
                        }
                        else if (key.Length > 0 && val.Length > 0 && key[0] != '@')
                        {
                            Rules[key] = val;
                        }
                    }
                    _lastWriteUtc = writeUtc;
                    _loadedOnce = true;
                    if (wasLoaded && Plugin.Log != null)
                    {
                        Plugin.Log.LogInfo(
                            "Hot-reloaded bazaar-spine-triggers.cfg (" +
                            SceneRules.Count + " scene rule(s), autoNormalize=" + _autoNormalizeScenes + ").");
                    }
                    return wasLoaded;
                }
                catch (Exception ex)
                {
                    if (Plugin.Log != null)
                    {
                        Plugin.Log.LogWarning("Failed reading bazaar-spine-triggers.cfg: " + ex.Message);
                    }
                    return false;
                }
            }
        }

        public static string NormalizePrefix(string skeletonDataName)
        {
            if (string.IsNullOrEmpty(skeletonDataName))
            {
                return string.Empty;
            }
            string prefix = skeletonDataName.Trim();
            const string suffix = "_SkeletonData";
            if (prefix.EndsWith(suffix, StringComparison.OrdinalIgnoreCase))
            {
                prefix = prefix.Substring(0, prefix.Length - suffix.Length);
            }
            return prefix;
        }

        public static bool TryGetPvpAnimation(string skeletonDataName, out string animationName)
        {
            ReloadIfNeeded();
            animationName = null;
            if (string.IsNullOrEmpty(skeletonDataName))
            {
                return false;
            }

            string prefix = NormalizePrefix(skeletonDataName);
            lock (Sync)
            {
                if (Rules.TryGetValue(prefix, out animationName))
                {
                    return !string.IsNullOrEmpty(animationName);
                }
                if (Rules.TryGetValue(skeletonDataName.Trim(), out animationName))
                {
                    return !string.IsNullOrEmpty(animationName);
                }
            }
            return false;
        }
    }

    internal static class SpineAnimationHelper
    {
        private static readonly Dictionary<int, float> LastTriggeredAt =
            new Dictionary<int, float>();
        private static readonly Dictionary<string, UnityEngine.Object> CachedOriginalAssets =
            new Dictionary<string, UnityEngine.Object>(StringComparer.OrdinalIgnoreCase);
        private static readonly System.Random Rng = new System.Random();

        private static Type _skeletonAnimationType;
        private static FieldInfo _skeletonDataAssetField;
        private static FieldInfo _validField;
        private static FieldInfo _skeletonField;
        private static PropertyInfo _animationStateProp;
        private static MethodInfo _initializeMethod;
        private static MethodInfo _initialize2Method;
        private static MethodInfo _updateMethod;
        private static MethodInfo _lateUpdateMethod;

        internal static Type SkeletonAnimationType
        {
            get { return EnsureBindings() ? _skeletonAnimationType : null; }
        }

        internal static UnityEngine.Object GetSkeletonDataAsset(Component skeleton)
        {
            if (skeleton == null || !EnsureBindings())
            {
                return null;
            }
            return _skeletonDataAssetField.GetValue(skeleton) as UnityEngine.Object;
        }

        internal static bool EnsureBindings()
        {
            if (_skeletonAnimationType != null)
            {
                return true;
            }
            _skeletonAnimationType = AccessTools.TypeByName("Spine.Unity.SkeletonAnimation");
            if (_skeletonAnimationType == null)
            {
                return false;
            }
            _skeletonDataAssetField = AccessTools.Field(_skeletonAnimationType, "skeletonDataAsset");
            _validField = AccessTools.Field(_skeletonAnimationType, "valid");
            _skeletonField = AccessTools.Field(_skeletonAnimationType, "skeleton");
            _animationStateProp = AccessTools.Property(_skeletonAnimationType, "AnimationState");
            _initialize2Method = AccessTools.Method(
                _skeletonAnimationType,
                "Initialize",
                new[] { typeof(bool), typeof(bool) });
            if (_initialize2Method == null)
            {
                _initializeMethod = AccessTools.Method(
                    _skeletonAnimationType,
                    "Initialize",
                    new[] { typeof(bool) });
            }
            _updateMethod = AccessTools.Method(
                _skeletonAnimationType,
                "Update",
                new[] { typeof(float) });
            _lateUpdateMethod = AccessTools.Method(
                _skeletonAnimationType,
                "LateUpdate",
                Type.EmptyTypes);
            return _skeletonDataAssetField != null && _animationStateProp != null;
        }

        private static void InvokeInitialize(Component skeleton, bool overwrite)
        {
            if (_initialize2Method != null)
            {
                _initialize2Method.Invoke(skeleton, new object[] { overwrite, true });
            }
            else if (_initializeMethod != null)
            {
                _initializeMethod.Invoke(skeleton, new object[] { overwrite });
            }
        }

        private static bool IsSkeletonValid(Component skeleton)
        {
            if (skeleton == null)
            {
                return false;
            }
            bool valid = _validField == null || Convert.ToBoolean(_validField.GetValue(skeleton));
            object skel = _skeletonField == null ? new object() : _skeletonField.GetValue(skeleton);
            return valid && skel != null;
        }

        public static bool RestoreOriginalOnOpponentPvpRoot(GameObject skinRoot)
        {
            if (skinRoot == null || !EnsureBindings())
            {
                return false;
            }
            string origBaseDir = TriggerConfig.OrigDir;
            if (string.IsNullOrEmpty(origBaseDir) || !Directory.Exists(origBaseDir))
            {
                return false;
            }

            Transform pvpNode = skinRoot.transform.Find("PvpScreen");
            Transform searchRoot = pvpNode != null ? pvpNode : skinRoot.transform;
            Component[] skeletons = searchRoot.GetComponentsInChildren(_skeletonAnimationType, true);
            if (skeletons == null || skeletons.Length == 0)
            {
                return false;
            }

            bool restoredAny = false;
            foreach (Component skeleton in skeletons)
            {
                if (skeleton == null)
                {
                    continue;
                }
                UnityEngine.Object currentDataAsset =
                    _skeletonDataAssetField.GetValue(skeleton) as UnityEngine.Object;
                if (currentDataAsset == null)
                {
                    continue;
                }
                if (currentDataAsset.name != null &&
                    currentDataAsset.name.StartsWith("OrigRuntime_", StringComparison.Ordinal))
                {
                    continue;
                }

                string prefix = TriggerConfig.NormalizePrefix(currentDataAsset.name);
                if (string.IsNullOrEmpty(prefix))
                {
                    continue;
                }

                UnityEngine.Object origAsset = GetOrCreateOriginalSkeletonDataAsset(
                    prefix,
                    origBaseDir,
                    currentDataAsset);
                if (origAsset == null)
                {
                    continue;
                }

                try
                {
                    _skeletonDataAssetField.SetValue(skeleton, origAsset);
                    InvokeInitialize(skeleton, true);

                    if (!IsSkeletonValid(skeleton))
                    {
                        // Rollback immediately so opponent hero can never vanish
                        _skeletonDataAssetField.SetValue(skeleton, currentDataAsset);
                        InvokeInitialize(skeleton, true);
                        if (Plugin.Log != null)
                        {
                            Plugin.Log.LogWarning(
                                "Restored opponent Spine was invalid for " + prefix +
                                "; rolled back to keep opponent visible.");
                        }
                        continue;
                    }

                    object state = _animationStateProp.GetValue(skeleton, null);
                    if (state != null)
                    {
                        string idleAnim = null;
                        PropertyInfo dataProp = AccessTools.Property(state.GetType(), "Data");
                        object stateData = dataProp == null ? null : dataProp.GetValue(state, null);
                        PropertyInfo skelDataProp = stateData == null
                            ? null
                            : AccessTools.Property(stateData.GetType(), "SkeletonData");
                        object skelData = skelDataProp == null ? null : skelDataProp.GetValue(stateData, null);
                        if (skelData != null)
                        {
                            idleAnim = ResolveAnimationName(skelData, "idle");
                            if (string.IsNullOrEmpty(idleAnim))
                            {
                                PropertyInfo animsProp = AccessTools.Property(skelData.GetType(), "Animations");
                                IEnumerable anims = animsProp == null ? null : animsProp.GetValue(skelData, null) as IEnumerable;
                                if (anims != null)
                                {
                                    foreach (object a in anims)
                                    {
                                        if (a == null) continue;
                                        PropertyInfo np = AccessTools.Property(a.GetType(), "Name");
                                        string nm = np == null ? null : np.GetValue(a, null) as string;
                                        if (!string.IsNullOrEmpty(nm))
                                        {
                                            idleAnim = nm;
                                            break;
                                        }
                                    }
                                }
                            }
                        }

                        if (!string.IsNullOrEmpty(idleAnim))
                        {
                            MethodInfo setAnim = AccessTools.Method(
                                state.GetType(),
                                "SetAnimation",
                                new[] { typeof(int), typeof(string), typeof(bool) });
                            if (setAnim != null)
                            {
                                setAnim.Invoke(state, new object[] { 0, idleAnim, true });
                            }
                        }
                    }
                    if (_updateMethod != null)
                    {
                        _updateMethod.Invoke(skeleton, new object[] { 0f });
                    }
                    if (_lateUpdateMethod != null)
                    {
                        _lateUpdateMethod.Invoke(skeleton, null);
                    }
                    restoredAny = true;
                    if (Plugin.Log != null)
                    {
                        Plugin.Log.LogInfo(
                            "Restored original Spine on opponent PvpScreen for " + prefix);
                    }
                }
                catch (Exception ex)
                {
                    try
                    {
                        _skeletonDataAssetField.SetValue(skeleton, currentDataAsset);
                        InvokeInitialize(skeleton, true);
                    }
                    catch
                    {
                    }
                    if (Plugin.Log != null)
                    {
                        Plugin.Log.LogWarning(
                            "Failed restoring original opponent Spine for " + prefix + ": " + ex.Message);
                    }
                }
            }
            return restoredAny;
        }

        internal static void KeepAlive(UnityEngine.Object obj)
        {
            if (obj == null)
            {
                return;
            }
            try
            {
                obj.hideFlags |= HideFlags.DontUnloadUnusedAsset;
                UnityEngine.Object.DontDestroyOnLoad(obj);
            }
            catch
            {
            }
        }

        private static bool IsCachedAssetAlive(UnityEngine.Object dataAsset)
        {
            if (dataAsset == null)
            {
                return false;
            }
            try
            {
                FieldInfo skelJsonField = AccessTools.Field(dataAsset.GetType(), "skeletonJSON");
                if (skelJsonField != null)
                {
                    UnityEngine.Object sj = skelJsonField.GetValue(dataAsset) as UnityEngine.Object;
                    if (sj == null)
                    {
                        return false;
                    }
                }
                FieldInfo skelDataField = AccessTools.Field(dataAsset.GetType(), "skeletonData");
                if (skelDataField != null && skelDataField.GetValue(dataAsset) == null)
                {
                    return false;
                }
                FieldInfo atlasAssetsField = AccessTools.Field(dataAsset.GetType(), "atlasAssets");
                Array arr = atlasAssetsField == null ? null : atlasAssetsField.GetValue(dataAsset) as Array;
                if (arr == null || arr.Length == 0)
                {
                    return false;
                }
                UnityEngine.Object first = arr.GetValue(0) as UnityEngine.Object;
                if (first == null)
                {
                    return false;
                }
                Material mat = ExtractPrimaryMaterial(dataAsset);
                if (mat == null || mat.mainTexture == null)
                {
                    return false;
                }
                return true;
            }
            catch
            {
                return false;
            }
        }

        private static UnityEngine.Object GetOrCreateOriginalSkeletonDataAsset(
            string prefix,
            string origBaseDir,
            UnityEngine.Object currentDataAsset)
        {
            UnityEngine.Object cached;
            if (CachedOriginalAssets.TryGetValue(prefix, out cached))
            {
                if (IsCachedAssetAlive(cached))
                {
                    return cached;
                }
                CachedOriginalAssets.Remove(prefix);
            }

            string folder = Path.Combine(origBaseDir, prefix);
            string skelPath = Path.Combine(folder, "orig.skel");
            string atlasPath = Path.Combine(folder, "orig.atlas");
            string pngPath = Path.Combine(folder, "orig.png");
            string metaPath = Path.Combine(folder, "meta.json");
            if (!File.Exists(skelPath) || !File.Exists(atlasPath) || !File.Exists(pngPath))
            {
                return null;
            }

            try
            {
                float origScale = ReadScaleFromMeta(metaPath, 0.01f);
                Material sourceMaterial = ExtractPrimaryMaterial(currentDataAsset);
                if (sourceMaterial == null)
                {
                    Shader fallbackShader = Shader.Find("Spine/Skeleton");
                    if (fallbackShader != null)
                    {
                        sourceMaterial = new Material(fallbackShader);
                    }
                }

                byte[] pngBytes = File.ReadAllBytes(pngPath);
                Texture2D tex = new Texture2D(2, 2, TextureFormat.RGBA32, false);
                tex.name = prefix;
                if (!LoadImageIntoTexture(tex, pngBytes))
                {
                    UnityEngine.Object.Destroy(tex);
                    return null;
                }
                tex.Apply(false, false);

                string atlasText = File.ReadAllText(atlasPath);
                TextAsset atlasTextAsset = new TextAsset(atlasText);
                atlasTextAsset.name = prefix + ".atlas";

                Type spineAtlasAssetType = AccessTools.TypeByName("Spine.Unity.SpineAtlasAsset");
                Type atlasAssetBaseType = AccessTools.TypeByName("Spine.Unity.AtlasAssetBase");
                Type skeletonDataAssetType = AccessTools.TypeByName("Spine.Unity.SkeletonDataAsset");
                Type atlasType = AccessTools.TypeByName("Spine.Atlas");
                Type skeletonBinaryType = AccessTools.TypeByName("Spine.SkeletonBinary");
                if (spineAtlasAssetType == null || atlasAssetBaseType == null ||
                    skeletonDataAssetType == null || atlasType == null || skeletonBinaryType == null)
                {
                    return null;
                }

                // SpineAtlasAsset.CreateRuntimeInstance(TextAsset, Texture2D[], Material, bool, Func<...>, bool)
                MethodInfo createAtlas = null;
                foreach (MethodInfo m in spineAtlasAssetType.GetMethods(BindingFlags.Public | BindingFlags.Static))
                {
                    if (m.Name != "CreateRuntimeInstance")
                    {
                        continue;
                    }
                    ParameterInfo[] ps = m.GetParameters();
                    if (ps.Length >= 4 &&
                        ps[0].ParameterType == typeof(TextAsset) &&
                        ps[1].ParameterType == typeof(Texture2D[]) &&
                        ps[2].ParameterType == typeof(Material) &&
                        ps[3].ParameterType == typeof(bool))
                    {
                        createAtlas = m;
                        break;
                    }
                }
                if (createAtlas == null)
                {
                    return null;
                }

                ParameterInfo[] createParams = createAtlas.GetParameters();
                object[] createArgs = new object[createParams.Length];
                createArgs[0] = atlasTextAsset;
                createArgs[1] = new[] { tex };
                createArgs[2] = sourceMaterial;
                createArgs[3] = true;
                for (int i = 4; i < createParams.Length; i++)
                {
                    createArgs[i] = createParams[i].HasDefaultValue ? createParams[i].DefaultValue : null;
                }
                object atlasAsset = createAtlas.Invoke(null, createArgs);
                if (atlasAsset == null)
                {
                    return null;
                }

                MethodInfo getAtlasMethod = AccessTools.Method(spineAtlasAssetType, "GetAtlas");
                object spineAtlas = null;
                if (getAtlasMethod != null)
                {
                    ParameterInfo[] gp = getAtlasMethod.GetParameters();
                    object[] gargs = new object[gp.Length];
                    for (int i = 0; i < gp.Length; i++)
                    {
                        gargs[i] = gp[i].HasDefaultValue ? gp[i].DefaultValue : false;
                    }
                    spineAtlas = getAtlasMethod.Invoke(atlasAsset, gargs);
                }
                if (spineAtlas == null)
                {
                    FieldInfo atlasField = AccessTools.Field(spineAtlasAssetType, "atlas");
                    spineAtlas = atlasField == null ? null : atlasField.GetValue(atlasAsset);
                }
                if (spineAtlas == null)
                {
                    return null;
                }

                Array atlasArray = Array.CreateInstance(atlasType, 1);
                atlasArray.SetValue(spineAtlas, 0);
                ConstructorInfo binCtor = skeletonBinaryType.GetConstructor(new[] { atlasArray.GetType() });
                if (binCtor == null)
                {
                    return null;
                }
                object skeletonBinary = binCtor.Invoke(new object[] { atlasArray });
                PropertyInfo scaleProp = AccessTools.Property(skeletonBinaryType, "Scale");
                if (scaleProp != null)
                {
                    scaleProp.SetValue(skeletonBinary, origScale, null);
                }
                MethodInfo readStream = AccessTools.Method(
                    skeletonBinaryType,
                    "ReadSkeletonData",
                    new[] { typeof(Stream) });
                if (readStream == null)
                {
                    return null;
                }

                object skeletonData;
                using (MemoryStream ms = new MemoryStream(File.ReadAllBytes(skelPath)))
                {
                    skeletonData = readStream.Invoke(skeletonBinary, new object[] { ms });
                }
                if (skeletonData == null)
                {
                    return null;
                }

                ScriptableObject sda = ScriptableObject.CreateInstance(skeletonDataAssetType);
                sda.name = "OrigRuntime_" + prefix;

                // CRITICAL: Spine.Unity.SkeletonDataAsset.GetSkeletonData() checks
                // `if (skeletonJSON == null) { Clear(); return null; }` BEFORE checking
                // the cached `skeletonData` field. Providing a non-null placeholder TextAsset
                // prevents SkeletonAnimation.Initialize() from wiping skeletonData!
                TextAsset dummySkelJson = new TextAsset("orig");
                dummySkelJson.name = prefix + ".skel.bytes";
                FieldInfo skelJsonField = AccessTools.Field(skeletonDataAssetType, "skeletonJSON");
                if (skelJsonField != null)
                {
                    skelJsonField.SetValue(sda, dummySkelJson);
                }

                Array atlasAssetArray = Array.CreateInstance(atlasAssetBaseType, 1);
                atlasAssetArray.SetValue(atlasAsset, 0);
                FieldInfo atlasAssetsField = AccessTools.Field(skeletonDataAssetType, "atlasAssets");
                if (atlasAssetsField != null)
                {
                    atlasAssetsField.SetValue(sda, atlasAssetArray);
                }
                FieldInfo scaleField = AccessTools.Field(skeletonDataAssetType, "scale");
                if (scaleField != null)
                {
                    scaleField.SetValue(sda, origScale);
                }

                MethodInfo initWithData = AccessTools.Method(skeletonDataAssetType, "InitializeWithData");
                if (initWithData != null)
                {
                    initWithData.Invoke(sda, new object[] { skeletonData });
                }
                MethodInfo fillStateData = AccessTools.Method(
                    skeletonDataAssetType,
                    "FillStateData",
                    new[] { typeof(bool) });
                if (fillStateData != null)
                {
                    fillStateData.Invoke(sda, new object[] { true });
                }

                KeepAlive(tex);
                KeepAlive(atlasAsset as UnityEngine.Object);
                KeepAlive(atlasTextAsset);
                KeepAlive(dummySkelJson);
                try
                {
                    FieldInfo matsField = AccessTools.Field(spineAtlasAssetType, "materials");
                    Material[] createdMats = matsField == null ? null : matsField.GetValue(atlasAsset) as Material[];
                    if (createdMats != null)
                    {
                        foreach (Material m in createdMats)
                        {
                            KeepAlive(m);
                        }
                    }
                }
                catch
                {
                }
                KeepAlive(sda);
                CachedOriginalAssets[prefix] = sda;
                return sda;
            }
            catch (Exception ex)
            {
                if (Plugin.Log != null)
                {
                    Plugin.Log.LogWarning(
                        "Failed building original SkeletonDataAsset for " + prefix + ": " + ex.Message);
                }
                return null;
            }
        }

        private static float ReadScaleFromMeta(string metaPath, float fallback)
        {
            if (!File.Exists(metaPath))
            {
                return fallback;
            }
            try
            {
                string text = File.ReadAllText(metaPath);
                Match m = Regex.Match(text, "\"scale\"\\s*:\\s*([-0-9.eE+]+)");
                float parsed;
                if (m.Success &&
                    float.TryParse(
                        m.Groups[1].Value,
                        NumberStyles.Float,
                        CultureInfo.InvariantCulture,
                        out parsed) &&
                    parsed > 0f)
                {
                    return parsed;
                }
            }
            catch
            {
            }
            return fallback;
        }

        private static Material ExtractPrimaryMaterial(UnityEngine.Object dataAsset)
        {
            if (dataAsset == null)
            {
                return null;
            }
            try
            {
                FieldInfo atlasAssetsField = AccessTools.Field(dataAsset.GetType(), "atlasAssets");
                Array arr = atlasAssetsField == null ? null : atlasAssetsField.GetValue(dataAsset) as Array;
                if (arr != null && arr.Length > 0)
                {
                    object first = arr.GetValue(0);
                    if (first != null)
                    {
                        PropertyInfo pmProp = AccessTools.Property(first.GetType(), "PrimaryMaterial");
                        if (pmProp != null)
                        {
                            Material mat = pmProp.GetValue(first, null) as Material;
                            if (mat != null)
                            {
                                return mat;
                            }
                        }
                        FieldInfo matsField = AccessTools.Field(first.GetType(), "materials");
                        Material[] mats = matsField == null ? null : matsField.GetValue(first) as Material[];
                        if (mats != null && mats.Length > 0 && mats[0] != null)
                        {
                            return mats[0];
                        }
                    }
                }
            }
            catch
            {
            }
            return null;
        }

        internal static bool LoadImageIntoTexture(Texture2D tex, byte[] pngBytes)
        {
            Type imgConv = AccessTools.TypeByName("UnityEngine.ImageConversion");
            if (imgConv == null)
            {
                return false;
            }
            MethodInfo loadMethod = AccessTools.Method(
                imgConv,
                "LoadImage",
                new[] { typeof(Texture2D), typeof(byte[]) });
            if (loadMethod == null)
            {
                return false;
            }
            object res = loadMethod.Invoke(null, new object[] { tex, pngBytes });
            return res is bool && (bool)res;
        }

        public static void TriggerOnPvpRoot(GameObject skinRoot)
        {
            if (skinRoot == null || !EnsureBindings())
            {
                return;
            }

            Transform pvpNode = skinRoot.transform.Find("PvpScreen");
            Transform searchRoot = pvpNode != null ? pvpNode : skinRoot.transform;
            Component[] skeletons = searchRoot.GetComponentsInChildren(_skeletonAnimationType, true);
            if (skeletons == null || skeletons.Length == 0)
            {
                return;
            }

            foreach (Component skeleton in skeletons)
            {
                if (skeleton == null)
                {
                    continue;
                }
                UnityEngine.Object dataAsset = _skeletonDataAssetField.GetValue(skeleton) as UnityEngine.Object;
                if (dataAsset == null)
                {
                    continue;
                }
                string pvpAnim;
                if (!TriggerConfig.TryGetPvpAnimation(dataAsset.name, out pvpAnim))
                {
                    continue;
                }
                if (string.Equals(pvpAnim, "idle", StringComparison.Ordinal))
                {
                    continue;
                }

                int instanceId = skeleton.GetInstanceID();
                float now = Time.unscaledTime;
                float prev;
                if (LastTriggeredAt.TryGetValue(instanceId, out prev) && (now - prev) < 0.6f)
                {
                    continue;
                }
                LastTriggeredAt[instanceId] = now;

                if (!TryPlayImmediate(skeleton, dataAsset.name, pvpAnim))
                {
                    Plugin.RunDelayed(RetryPlayCoroutine(skeleton, dataAsset.name, pvpAnim));
                }
            }
        }

        private static IEnumerator RetryPlayCoroutine(
            Component skeleton,
            string dataAssetName,
            string pvpAnim)
        {
            for (int frame = 0; frame < 8; frame++)
            {
                yield return null;
                if (skeleton == null)
                {
                    yield break;
                }
                if (TryPlayImmediate(skeleton, dataAssetName, pvpAnim))
                {
                    yield break;
                }
            }
        }

        private static bool TryPlayImmediate(
            Component skeleton,
            string dataAssetName,
            string requestedAnim)
        {
            try
            {
                object state = _animationStateProp.GetValue(skeleton, null);
                if (state == null)
                {
                    InvokeInitialize(skeleton, false);
                    state = _animationStateProp.GetValue(skeleton, null);
                }
                if (state == null)
                {
                    return false;
                }

                PropertyInfo dataProp = AccessTools.Property(state.GetType(), "Data");
                object stateData = dataProp == null ? null : dataProp.GetValue(state, null);
                PropertyInfo skelDataProp = stateData == null
                    ? null
                    : AccessTools.Property(stateData.GetType(), "SkeletonData");
                object skelData = skelDataProp == null ? null : skelDataProp.GetValue(stateData, null);
                if (skelData == null)
                {
                    return false;
                }

                string[] rawCandidates = requestedAnim.Split(
                    new[] { ',', '|', ';' },
                    StringSplitOptions.RemoveEmptyEntries);
                List<string> validAnims = new List<string>();
                foreach (string rawCandidate in rawCandidates)
                {
                    string trimmed = rawCandidate.Trim();
                    if (trimmed.Length == 0)
                    {
                        continue;
                    }
                    string resolved = ResolveAnimationName(skelData, trimmed);
                    if (!string.IsNullOrEmpty(resolved) && !validAnims.Contains(resolved))
                    {
                        validAnims.Add(resolved);
                    }
                }

                if (validAnims.Count == 0)
                {
                    if (Plugin.Log != null)
                    {
                        Plugin.Log.LogWarning(
                            "PvP animation '" + requestedAnim + "' not found on " + dataAssetName);
                    }
                    return true;
                }

                string matchedAnim = validAnims.Count == 1
                    ? validAnims[0]
                    : validAnims[Rng.Next(validAnims.Count)];

                MethodInfo setAnim = AccessTools.Method(
                    state.GetType(),
                    "SetAnimation",
                    new[] { typeof(int), typeof(string), typeof(bool) });
                MethodInfo addAnim = AccessTools.Method(
                    state.GetType(),
                    "AddAnimation",
                    new[] { typeof(int), typeof(string), typeof(bool), typeof(float) });
                if (setAnim == null)
                {
                    return false;
                }

                setAnim.Invoke(state, new object[] { 0, matchedAnim, false });
                if (addAnim != null)
                {
                    string idleAnim = ResolveAnimationName(skelData, "idle");
                    if (!string.IsNullOrEmpty(idleAnim))
                    {
                        addAnim.Invoke(state, new object[] { 0, idleAnim, true, 0f });
                    }
                }
                if (_updateMethod != null)
                {
                    _updateMethod.Invoke(skeleton, new object[] { 0f });
                }

                if (Plugin.Log != null)
                {
                    string poolInfo = validAnims.Count > 1
                        ? " (random from " + string.Join("/", validAnims.ToArray()) + ")"
                        : string.Empty;
                    Plugin.Log.LogInfo(
                        "Triggered PvP Spine animation '" + matchedAnim + "'" +
                        poolInfo + " -> 'idle' on " + dataAssetName);
                }
                return true;
            }
            catch (Exception ex)
            {
                if (Plugin.Log != null)
                {
                    Plugin.Log.LogWarning("Failed to trigger PvP Spine animation: " + ex.Message);
                }
                return true;
            }
        }

        private static string ResolveAnimationName(object skeletonData, string desired)
        {
            MethodInfo findAnim = AccessTools.Method(
                skeletonData.GetType(),
                "FindAnimation",
                new[] { typeof(string) });
            if (findAnim != null)
            {
                object exact = findAnim.Invoke(skeletonData, new object[] { desired });
                if (exact != null)
                {
                    PropertyInfo nameProp = AccessTools.Property(exact.GetType(), "Name");
                    return nameProp == null ? desired : (nameProp.GetValue(exact, null) as string ?? desired);
                }
            }

            PropertyInfo animsProp = AccessTools.Property(skeletonData.GetType(), "Animations");
            IEnumerable anims = animsProp == null ? null : animsProp.GetValue(skeletonData, null) as IEnumerable;
            if (anims != null)
            {
                foreach (object anim in anims)
                {
                    if (anim == null)
                    {
                        continue;
                    }
                    PropertyInfo nameProp = AccessTools.Property(anim.GetType(), "Name");
                    string name = nameProp == null ? null : nameProp.GetValue(anim, null) as string;
                    if (!string.IsNullOrEmpty(name) &&
                        string.Equals(name, desired, StringComparison.OrdinalIgnoreCase))
                    {
                        return name;
                    }
                }
            }
            return null;
        }
    }

    internal sealed class ScenePlacementAnchor : MonoBehaviour
    {
        internal static readonly List<ScenePlacementAnchor> ActiveAnchors =
            new List<ScenePlacementAnchor>();

        public bool Captured;
        public Vector3 OrigLocalPosition;
        public Vector3 OrigLocalScale;
        public GameObject SkinRoot;
        public string PlacementName;
        public string Prefix;
        public bool IsLocalPlayer;
        public string LastLoggedKey;

        private void Awake()
        {
            if (!ActiveAnchors.Contains(this))
            {
                ActiveAnchors.Add(this);
            }
        }

        private void OnDestroy()
        {
            ActiveAnchors.Remove(this);
        }

        public void EnsureCaptured()
        {
            if (Captured)
            {
                return;
            }
            OrigLocalPosition = transform.localPosition;
            OrigLocalScale = transform.localScale;
            Captured = true;
        }

        public void RestoreOriginal()
        {
            if (!Captured)
            {
                return;
            }
            transform.localPosition = OrigLocalPosition;
            transform.localScale = OrigLocalScale;
        }

        private void LateUpdate()
        {
            if (!Captured || !IsLocalPlayer)
            {
                return;
            }
            // Prevent original left-facing hero prefabs (Mak/Pygmalien/Stelle/Karnok)
            // or PvP transition timelines from horizontally mirroring the local player's custom skin.
            if (transform.lossyScale.x < 0f)
            {
                Vector3 s = transform.localScale;
                s.x = -s.x;
                transform.localScale = s;
            }
        }
    }

    internal static class ScenePlacementHelper
    {
        private const float WorldUnitsPerUiUnit = 0.01f;

        private static Transform ResolveSceneSkeletonTransform(Transform placementNode, Component skeleton)
        {
            if (placementNode == null || skeleton == null)
            {
                return null;
            }
            Transform cur = skeleton.transform;
            while (cur != null && cur.parent != placementNode)
            {
                cur = cur.parent;
            }
            return cur != null ? cur : skeleton.transform;
        }

        private static float GetMainMenuOrigScaleY(GameObject skinRoot, Type skelType)
        {
            if (skinRoot == null || skelType == null)
            {
                return 0f;
            }
            Transform mainNode = skinRoot.transform.Find("MainMenu");
            if (mainNode == null)
            {
                return 0f;
            }
            Component[] skeletons = mainNode.GetComponentsInChildren(skelType, true);
            if (skeletons == null || skeletons.Length == 0)
            {
                return 0f;
            }
            foreach (Component skeleton in skeletons)
            {
                if (skeleton == null)
                {
                    continue;
                }
                Transform target = ResolveSceneSkeletonTransform(mainNode, skeleton);
                if (target == null)
                {
                    continue;
                }
                ScenePlacementAnchor anchor = target.GetComponent<ScenePlacementAnchor>();
                if (anchor != null && anchor.Captured)
                {
                    float sy = Math.Abs(anchor.OrigLocalScale.y);
                    if (sy > 0.001f)
                    {
                        return sy;
                    }
                }
                else
                {
                    float sy = Math.Abs(target.localScale.y);
                    if (sy > 0.001f)
                    {
                        return sy;
                    }
                }
            }
            return 0f;
        }

        public static void RestoreIfAnchored(GameObject skinRoot, string placementName)
        {
            if (skinRoot == null || string.IsNullOrEmpty(placementName))
            {
                return;
            }
            Transform placementNode = skinRoot.transform.Find(placementName);
            if (placementNode == null)
            {
                return;
            }
            ScenePlacementAnchor[] anchors = placementNode.GetComponentsInChildren<ScenePlacementAnchor>(true);
            if (anchors == null)
            {
                return;
            }
            foreach (ScenePlacementAnchor anchor in anchors)
            {
                if (anchor == null)
                {
                    continue;
                }
                anchor.IsLocalPlayer = false;
                anchor.RestoreOriginal();
            }
        }

        public static void ApplyToScreenRoot(GameObject skinRoot, string placementName, bool isLocalPlayer)
        {
            if (skinRoot == null || string.IsNullOrEmpty(placementName))
            {
                return;
            }
            Type skelType = SpineAnimationHelper.SkeletonAnimationType;
            if (skelType == null)
            {
                return;
            }

            Transform placementNode = skinRoot.transform.Find(placementName);
            if (placementNode == null)
            {
                return;
            }

            if (!isLocalPlayer)
            {
                RestoreIfAnchored(skinRoot, placementName);
                return;
            }

            Component[] skeletons = placementNode.GetComponentsInChildren(skelType, true);
            if (skeletons == null || skeletons.Length == 0)
            {
                return;
            }

            float mainMenuScaleY = GetMainMenuOrigScaleY(skinRoot, skelType);
            foreach (Component skeleton in skeletons)
            {
                if (skeleton == null)
                {
                    continue;
                }
                UnityEngine.Object dataAsset = SpineAnimationHelper.GetSkeletonDataAsset(skeleton);
                if (dataAsset == null)
                {
                    continue;
                }
                if (dataAsset.name != null &&
                    dataAsset.name.StartsWith("OrigRuntime_", StringComparison.Ordinal))
                {
                    continue;
                }
                string prefix = TriggerConfig.NormalizePrefix(dataAsset.name);
                if (string.IsNullOrEmpty(prefix) || !TriggerConfig.IsManagedPrefix(prefix))
                {
                    continue;
                }

                Transform target = ResolveSceneSkeletonTransform(placementNode, skeleton);
                if (target == null)
                {
                    continue;
                }

                ScenePlacementAnchor anchor = target.GetComponent<ScenePlacementAnchor>();
                if (anchor == null)
                {
                    anchor = target.gameObject.AddComponent<ScenePlacementAnchor>();
                }
                anchor.EnsureCaptured();
                anchor.SkinRoot = skinRoot;
                anchor.PlacementName = placementName;
                anchor.Prefix = prefix;
                anchor.IsLocalPlayer = true;

                ApplyRuleToAnchor(anchor, mainMenuScaleY);
            }
        }

        private static void ApplyRuleToAnchor(ScenePlacementAnchor anchor, float mainMenuScaleY)
        {
            if (anchor == null || !anchor.Captured)
            {
                return;
            }
            float baseMult = 1f;
            if (TriggerConfig.AutoNormalizeScenes &&
                !string.Equals(anchor.PlacementName, "MainMenu", StringComparison.OrdinalIgnoreCase) &&
                mainMenuScaleY > 0.01f)
            {
                float sceneScaleY = Math.Abs(anchor.OrigLocalScale.y);
                if (sceneScaleY > 0.01f)
                {
                    float ratio = mainMenuScaleY / sceneScaleY;
                    if (ratio < 0.99f && ratio > 0.35f)
                    {
                        baseMult = ratio;
                    }
                }
            }

            ScenePlacementRule rule;
            if (!TriggerConfig.TryGetSceneRule(anchor.Prefix, anchor.PlacementName, out rule))
            {
                rule = ScenePlacementRule.Identity;
            }

            float finalMult = baseMult * rule.ScaleMultiplier;
            float dx = rule.OffsetX * WorldUnitsPerUiUnit;
            float dy = rule.OffsetY * WorldUnitsPerUiUnit;

            // Official prefabs for Mak/Pygmalien/Stelle/Karnok use negative localScale.x
            // in PvpScreen (and Karnok in EndOfDay/EndOfGame) to flip left-facing vanilla art.
            // Keep the local player's custom Spine skin un-mirrored (world lossyScale.x > 0).
            float parentSignX =
                (anchor.transform.parent != null && anchor.transform.parent.lossyScale.x < 0f)
                    ? -1f
                    : 1f;
            float unmirroredScaleX = Math.Abs(anchor.OrigLocalScale.x) * finalMult * parentSignX;

            Vector3 newScale = new Vector3(
                unmirroredScaleX,
                anchor.OrigLocalScale.y * finalMult,
                anchor.OrigLocalScale.z);
            Vector3 newPos = new Vector3(
                anchor.OrigLocalPosition.x + dx,
                anchor.OrigLocalPosition.y + dy,
                anchor.OrigLocalPosition.z);

            anchor.transform.localScale = newScale;
            anchor.transform.localPosition = newPos;

            string logKey = string.Format(
                CultureInfo.InvariantCulture,
                "{0}|{1}|{2:F3}|{3:F2}|{4:F2}|{5:F3}|{6:F4}",
                anchor.Prefix,
                anchor.PlacementName,
                baseMult,
                rule.OffsetX,
                rule.OffsetY,
                rule.ScaleMultiplier,
                newScale.x);
            if (!string.Equals(anchor.LastLoggedKey, logKey, StringComparison.Ordinal))
            {
                anchor.LastLoggedKey = logKey;
                if (Plugin.Log != null)
                {
                    Plugin.Log.LogInfo(string.Format(
                        CultureInfo.InvariantCulture,
                        "ScenePlacement {0}.{1}: origPos=({2:F2},{3:F2}) origScale=({4:F4},{5:F4}) norm={6:F3} user=({7:F1},{8:F1},{9:F2}x) -> pos=({10:F2},{11:F2}) scale=({12:F4},{13:F4})",
                        anchor.Prefix,
                        anchor.PlacementName,
                        anchor.OrigLocalPosition.x,
                        anchor.OrigLocalPosition.y,
                        anchor.OrigLocalScale.x,
                        anchor.OrigLocalScale.y,
                        baseMult,
                        rule.OffsetX,
                        rule.OffsetY,
                        rule.ScaleMultiplier,
                        newPos.x,
                        newPos.y,
                        newScale.x,
                        newScale.y));
                }
            }
        }

        public static void ReapplyAllLive()
        {
            Type skelType = SpineAnimationHelper.SkeletonAnimationType;
            for (int i = ScenePlacementAnchor.ActiveAnchors.Count - 1; i >= 0; i--)
            {
                ScenePlacementAnchor anchor = ScenePlacementAnchor.ActiveAnchors[i];
                if (anchor == null)
                {
                    ScenePlacementAnchor.ActiveAnchors.RemoveAt(i);
                    continue;
                }
                if (!anchor.IsLocalPlayer || !anchor.Captured)
                {
                    continue;
                }
                if (!TriggerConfig.IsManagedPrefix(anchor.Prefix))
                {
                    anchor.RestoreOriginal();
                    continue;
                }
                float mainMenuScaleY = GetMainMenuOrigScaleY(anchor.SkinRoot, skelType);
                ApplyRuleToAnchor(anchor, mainMenuScaleY);
            }
        }
    }

    [HarmonyPatch]
    internal static class PvpScreenSpineTriggerPatch
    {
        private static Type _displayType;
        private static FieldInfo _skinEditActiveSkinField;
        private static FieldInfo _placementField;
        private static FieldInfo _cachedSkinMaterialsField;

        private static Type _heroViewTransitionType;
        private static FieldInfo _selectedHeroField;
        private static FieldInfo _isHeroField;

        private static bool Prepare()
        {
            _displayType = AccessTools.TypeByName("HeroSelectDisplay");
            if (_displayType == null)
            {
                return false;
            }
            _skinEditActiveSkinField = AccessTools.Field(_displayType, "_skinEditActiveSkin");
            _placementField = AccessTools.Field(_displayType, "screenToDisplaySkinFor");
            _cachedSkinMaterialsField = AccessTools.Field(_displayType, "_cachedSkinMaterials");

            _heroViewTransitionType = AccessTools.TypeByName("HeroViewTransition");
            if (_heroViewTransitionType != null)
            {
                _selectedHeroField = AccessTools.Field(_heroViewTransitionType, "_selectedHero");
                _isHeroField = AccessTools.Field(_heroViewTransitionType, "_isHero");
            }

            return TargetMethod() != null &&
                _skinEditActiveSkinField != null &&
                _placementField != null;
        }

        private static MethodBase TargetMethod()
        {
            return _displayType == null
                ? null
                : AccessTools.Method(_displayType, "AnimateMaterialsIn");
        }

        private static GameObject ResolveSkinRoot(object display)
        {
            object activeSkin = _skinEditActiveSkinField.GetValue(display);
            GameObject root = activeSkin as GameObject;
            if (root == null)
            {
                Component comp = activeSkin as Component;
                if (comp != null)
                {
                    root = comp.gameObject;
                }
            }
            return root;
        }

        private static string GetPlacementName(object display)
        {
            object placement = _placementField.GetValue(display);
            return placement == null ? string.Empty : placement.ToString();
        }

        [HarmonyPriority(Priority.First)]
        private static void Prefix(object __instance)
        {
            if (__instance == null || !TriggerConfig.HasAnyFeatureEnabled())
            {
                return;
            }
            string placementName = GetPlacementName(__instance);
            if (string.IsNullOrEmpty(placementName))
            {
                return;
            }
            GameObject root = ResolveSkinRoot(__instance);
            if (root == null)
            {
                return;
            }

            if (string.Equals(placementName, "PvpScreen", StringComparison.Ordinal))
            {
                bool isHero;
                if (!TryResolveOwnership(__instance, out isHero))
                {
                    return;
                }
                if (!isHero)
                {
                    ScenePlacementHelper.RestoreIfAnchored(root, "PvpScreen");
                    if (TriggerConfig.PvpPlayerOnly)
                    {
                        SpineAnimationHelper.RestoreOriginalOnOpponentPvpRoot(root);
                    }
                }
                else
                {
                    ScenePlacementHelper.ApplyToScreenRoot(root, "PvpScreen", true);
                }
                return;
            }

            // Non-PvpScreen SkinEdit placements (MainMenu, EndOfDayScreen, EndOfGameScreen, CollectionsScreen)
            // are local-player-only surfaces.
            ScenePlacementHelper.ApplyToScreenRoot(root, placementName, true);
        }

        [HarmonyPriority(Priority.Last)]
        private static void Postfix(object __instance)
        {
            if (__instance == null || !TriggerConfig.HasAnyFeatureEnabled())
            {
                return;
            }
            string placementName = GetPlacementName(__instance);
            if (string.IsNullOrEmpty(placementName))
            {
                return;
            }
            GameObject root = ResolveSkinRoot(__instance);
            if (root == null)
            {
                return;
            }

            if (string.Equals(placementName, "PvpScreen", StringComparison.Ordinal))
            {
                bool isHero;
                if (!TryResolveOwnership(__instance, out isHero) || !isHero)
                {
                    return;
                }
                ScenePlacementHelper.ApplyToScreenRoot(root, "PvpScreen", true);
                if (TriggerConfig.RuleCount > 0)
                {
                    SpineAnimationHelper.TriggerOnPvpRoot(root);
                }
                return;
            }

            ScenePlacementHelper.ApplyToScreenRoot(root, placementName, true);
        }

        private static bool TryResolveOwnership(object display, out bool isHero)
        {
            isHero = false;
            if (_heroViewTransitionType == null ||
                _selectedHeroField == null ||
                _isHeroField == null)
            {
                return false;
            }

            Component comp = display as Component;
            if (comp != null)
            {
                Component parent = comp.GetComponentInParent(_heroViewTransitionType) as Component;
                if (parent != null &&
                    object.ReferenceEquals(_selectedHeroField.GetValue(parent), display))
                {
                    isHero = Convert.ToBoolean(_isHeroField.GetValue(parent));
                    return true;
                }
            }

            UnityEngine.Object[] all = Resources.FindObjectsOfTypeAll(_heroViewTransitionType);
            if (all != null)
            {
                foreach (UnityEngine.Object candidate in all)
                {
                    if (candidate != null &&
                        object.ReferenceEquals(_selectedHeroField.GetValue(candidate), display))
                    {
                        isHero = Convert.ToBoolean(_isHeroField.GetValue(candidate));
                        return true;
                    }
                }
            }
            return false;
        }
    }

    [HarmonyPatch]
    internal static class SkinEditLoadPlacementPatch
    {
        private const string SkinTypeName =
            "TheBazaar.Assets.Scripts.ScriptableObjectsScripts.SkinAssetDataSO";

        private static Type _skinType;

        private static bool Prepare()
        {
            _skinType = AccessTools.TypeByName(SkinTypeName);
            return TargetMethod() != null;
        }

        private static MethodBase TargetMethod()
        {
            return _skinType == null
                ? null
                : AccessTools.Method(_skinType, "LoadSkinEditSkinAsync");
        }

        private static void Postfix(object[] __args, object __result)
        {
            if (__result == null || !TriggerConfig.HasAnyFeatureEnabled())
            {
                return;
            }
            string placementName =
                __args != null && __args.Length > 0 && __args[0] != null
                    ? __args[0].ToString()
                    : string.Empty;
            if (string.IsNullOrEmpty(placementName) ||
                string.Equals(placementName, "PvpScreen", StringComparison.Ordinal))
            {
                // PvpScreen waits for AnimateMaterialsIn so _isHero proves local ownership.
                return;
            }
            Plugin.RunDelayed(WaitForSkinLoadAndApply(__result, placementName));
        }

        private static IEnumerator WaitForSkinLoadAndApply(object taskObj, string placementName)
        {
            PropertyInfo isCompletedProp = AccessTools.Property(taskObj.GetType(), "IsCompleted");
            PropertyInfo isFaultedProp = AccessTools.Property(taskObj.GetType(), "IsFaulted");
            PropertyInfo isCanceledProp = AccessTools.Property(taskObj.GetType(), "IsCanceled");
            PropertyInfo resultProp = AccessTools.Property(taskObj.GetType(), "Result");
            if (isCompletedProp == null || resultProp == null)
            {
                yield break;
            }

            for (int frame = 0; frame < 180; frame++)
            {
                bool completed = false;
                try
                {
                    completed = Convert.ToBoolean(isCompletedProp.GetValue(taskObj, null));
                }
                catch
                {
                    yield break;
                }
                if (completed)
                {
                    break;
                }
                yield return null;
            }

            try
            {
                if (!Convert.ToBoolean(isCompletedProp.GetValue(taskObj, null)))
                {
                    yield break;
                }
                if (isFaultedProp != null && Convert.ToBoolean(isFaultedProp.GetValue(taskObj, null)))
                {
                    yield break;
                }
                if (isCanceledProp != null && Convert.ToBoolean(isCanceledProp.GetValue(taskObj, null)))
                {
                    yield break;
                }
                object res = resultProp.GetValue(taskObj, null);
                GameObject root = res as GameObject;
                if (root == null)
                {
                    Component comp = res as Component;
                    if (comp != null)
                    {
                        root = comp.gameObject;
                    }
                }
                if (root != null)
                {
                    ScenePlacementHelper.ApplyToScreenRoot(root, placementName, true);
                }
            }
            catch (Exception ex)
            {
                if (Plugin.Log != null)
                {
                    Plugin.Log.LogWarning(
                        "Failed applying SkinEdit placement after load (" + placementName + "): " + ex.Message);
                }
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

    internal sealed class AnimatedPortraitClip
    {
        public string Prefix;
        public string FilePath;
        public DateTime FileWriteUtc;
        public Texture2D Texture;
        public Sprite[] Frames;
        public float Fps;
        public long LastUsedTick;

        public bool IsAlive()
        {
            return Texture != null && Frames != null && Frames.Length > 0 && Frames[0] != null;
        }

        public void Touch()
        {
            LastUsedTick = DateTime.UtcNow.Ticks;
        }

        public void DisposeResources()
        {
            if (Frames != null)
            {
                for (int i = 0; i < Frames.Length; i++)
                {
                    if (Frames[i] != null)
                    {
                        UnityEngine.Object.Destroy(Frames[i]);
                        Frames[i] = null;
                    }
                }
                Frames = null;
            }
            if (Texture != null)
            {
                UnityEngine.Object.Destroy(Texture);
                Texture = null;
            }
        }
    }

    internal sealed class AnimatedPortraitDriver : MonoBehaviour
    {
        private SpriteRenderer _spriteRenderer;
        private Component _uiImage;
        private PropertyInfo _uiImageSpriteProp;
        private Sprite _origSprite;
        private Sprite _lastAssigned;
        private AnimatedPortraitClip _clip;
        private float _elapsed;

        public AnimatedPortraitClip Clip
        {
            get { return _clip; }
        }

        public void ConfigureSpriteRenderer(SpriteRenderer sr, Sprite origSprite, AnimatedPortraitClip clip)
        {
            _spriteRenderer = sr;
            _uiImage = null;
            _uiImageSpriteProp = null;
            _origSprite = origSprite;
            _clip = clip;
            _lastAssigned = null;
            _elapsed = 0f;
            ApplyFrame(0);
        }

        public void ConfigureUiImage(Component img, PropertyInfo spriteProp, Sprite origSprite, AnimatedPortraitClip clip)
        {
            _spriteRenderer = null;
            _uiImage = img;
            _uiImageSpriteProp = spriteProp;
            _origSprite = origSprite;
            _clip = clip;
            _lastAssigned = null;
            _elapsed = 0f;
            ApplyFrame(0);
        }

        private Sprite GetCurrentSprite()
        {
            if (_spriteRenderer != null)
            {
                return _spriteRenderer.sprite;
            }
            if (_uiImage != null && _uiImageSpriteProp != null)
            {
                return _uiImageSpriteProp.GetValue(_uiImage, null) as Sprite;
            }
            return null;
        }

        private void SetCurrentSprite(Sprite s)
        {
            if (_spriteRenderer != null)
            {
                _spriteRenderer.sprite = s;
            }
            else if (_uiImage != null && _uiImageSpriteProp != null)
            {
                _uiImageSpriteProp.SetValue(_uiImage, s, null);
            }
        }

        private void ApplyFrame(int index)
        {
            if (_clip == null || !_clip.IsAlive())
            {
                return;
            }
            Sprite target = _clip.Frames[index % _clip.Frames.Length];
            if (target != null && !object.ReferenceEquals(target, GetCurrentSprite()))
            {
                SetCurrentSprite(target);
                _lastAssigned = target;
            }
        }

        private void Update()
        {
            if (_clip == null || !_clip.IsAlive())
            {
                return;
            }
            if (_spriteRenderer == null && _uiImage == null)
            {
                return;
            }

            Sprite current = GetCurrentSprite();
            // Respect temporary in-combat portrait swaps (e.g. PortraitSwapSystem):
            // if the game switched away to another Sprite, pause until OrigSprite returns.
            if (current != null &&
                !object.ReferenceEquals(current, _origSprite) &&
                !object.ReferenceEquals(current, _lastAssigned))
            {
                return;
            }

            float dt = Time.unscaledDeltaTime;
            if (dt < 0f)
            {
                dt = 0f;
            }
            else if (dt > 0.25f)
            {
                dt = 0.25f;
            }
            _elapsed += dt;
            int idx = (int)(_elapsed * _clip.Fps);
            if (idx < 0)
            {
                idx = 0;
            }
            ApplyFrame(idx % _clip.Frames.Length);
        }
    }

    internal static class AnimatedPortraitHelper
    {
        private sealed class PreloadedPngEntry
        {
            public DateTime WriteUtc;
            public byte[] Bytes;
        }

        private const int MaxCachedClips = 2;
        private const int MaxPreloadedFiles = 8;
        private const long MaxPreloadFileBytes = 32L * 1024L * 1024L;

        private static readonly Dictionary<string, AnimatedPortraitClip> CachedClips =
            new Dictionary<string, AnimatedPortraitClip>(StringComparer.OrdinalIgnoreCase);
        private static readonly Dictionary<int, AnimatedPortraitClip> RegisteredSprites =
            new Dictionary<int, AnimatedPortraitClip>();
        private static readonly object PreloadSync = new object();
        private static readonly Dictionary<string, PreloadedPngEntry> PreloadedPngBytes =
            new Dictionary<string, PreloadedPngEntry>(StringComparer.OrdinalIgnoreCase);

        private static bool _checkedUiImageType;
        private static Type _uiImageType;
        private static PropertyInfo _uiImageSpriteProp;

        public static bool HasRegisteredSprites
        {
            get { return RegisteredSprites.Count > 0; }
        }

        public static void PreheatAsync()
        {
            List<string> paths = TriggerConfig.GetAllPortraitAnimPaths();
            if (paths == null || paths.Count == 0)
            {
                return;
            }
            ThreadPool.QueueUserWorkItem(delegate
            {
                int loaded = 0;
                for (int i = 0; i < paths.Count && loaded < MaxPreloadedFiles; i++)
                {
                    string filePath = paths[i];
                    if (string.IsNullOrEmpty(filePath))
                    {
                        continue;
                    }
                    try
                    {
                        FileInfo fi = new FileInfo(filePath);
                        if (!fi.Exists || fi.Length <= 0 || fi.Length > MaxPreloadFileBytes)
                        {
                            continue;
                        }
                        DateTime writeUtc = fi.LastWriteTimeUtc;
                        lock (PreloadSync)
                        {
                            PreloadedPngEntry existing;
                            if (PreloadedPngBytes.TryGetValue(filePath, out existing) &&
                                existing != null &&
                                existing.WriteUtc == writeUtc &&
                                existing.Bytes != null)
                            {
                                loaded++;
                                continue;
                            }
                        }
                        byte[] raw = File.ReadAllBytes(filePath);
                        lock (PreloadSync)
                        {
                            if (PreloadedPngBytes.Count >= MaxPreloadedFiles &&
                                !PreloadedPngBytes.ContainsKey(filePath))
                            {
                                break;
                            }
                            PreloadedPngEntry entry = new PreloadedPngEntry();
                            entry.WriteUtc = writeUtc;
                            entry.Bytes = raw;
                            PreloadedPngBytes[filePath] = entry;
                        }
                        loaded++;
                    }
                    catch
                    {
                    }
                }
            });
        }

        private static byte[] TryConsumePreloadedBytes(string filePath, DateTime expectedWriteUtc)
        {
            lock (PreloadSync)
            {
                PreloadedPngEntry entry;
                if (PreloadedPngBytes.TryGetValue(filePath, out entry))
                {
                    PreloadedPngBytes.Remove(filePath);
                    if (entry != null && entry.WriteUtc == expectedWriteUtc && entry.Bytes != null)
                    {
                        return entry.Bytes;
                    }
                }
            }
            return null;
        }

        private static void RemoveRegisteredClipRefs(AnimatedPortraitClip evicted)
        {
            if (evicted == null || RegisteredSprites.Count == 0)
            {
                return;
            }
            List<int> staleIds = null;
            foreach (KeyValuePair<int, AnimatedPortraitClip> kv in RegisteredSprites)
            {
                if (object.ReferenceEquals(kv.Value, evicted))
                {
                    if (staleIds == null)
                    {
                        staleIds = new List<int>();
                    }
                    staleIds.Add(kv.Key);
                }
            }
            if (staleIds != null)
            {
                for (int i = 0; i < staleIds.Count; i++)
                {
                    RegisteredSprites.Remove(staleIds[i]);
                }
            }
        }

        private static void EvictOldestClipsIfNeeded(string keepCacheKey)
        {
            while (CachedClips.Count > MaxCachedClips)
            {
                string oldestKey = null;
                long oldestTick = long.MaxValue;
                foreach (KeyValuePair<string, AnimatedPortraitClip> kv in CachedClips)
                {
                    if (string.Equals(kv.Key, keepCacheKey, StringComparison.OrdinalIgnoreCase))
                    {
                        continue;
                    }
                    long tick = kv.Value != null ? kv.Value.LastUsedTick : 0L;
                    if (tick < oldestTick)
                    {
                        oldestTick = tick;
                        oldestKey = kv.Key;
                    }
                }
                if (oldestKey == null)
                {
                    break;
                }
                AnimatedPortraitClip evicted = CachedClips[oldestKey];
                CachedClips.Remove(oldestKey);
                RemoveRegisteredClipRefs(evicted);
                if (evicted != null)
                {
                    evicted.DisposeResources();
                    if (Plugin.Log != null)
                    {
                        Plugin.Log.LogInfo(
                            "Evicted cached animated portrait clip from VRAM: " + evicted.Prefix);
                    }
                }
            }
        }

        public static void ClearAll()
        {
            foreach (AnimatedPortraitClip clip in CachedClips.Values)
            {
                if (clip != null)
                {
                    clip.DisposeResources();
                }
            }
            CachedClips.Clear();
            RegisteredSprites.Clear();
            lock (PreloadSync)
            {
                PreloadedPngBytes.Clear();
            }
        }

        public static bool AttachToSpriteRenderer(string skinAssetName, SpriteRenderer sr)
        {
            if (sr == null || sr.sprite == null || string.IsNullOrEmpty(skinAssetName))
            {
                return false;
            }
            if (IsOpponentTransform(sr.transform))
            {
                return false;
            }
            PortraitAnimRule rule;
            if (!TriggerConfig.TryGetPortraitAnim(skinAssetName, out rule))
            {
                return false;
            }
            string prefix = TriggerConfig.NormalizeSkinPrefix(skinAssetName);
            Sprite origSprite = sr.sprite;
            AnimatedPortraitClip clip = GetOrLoadClip(prefix, rule, origSprite);
            if (clip == null)
            {
                return false;
            }
            RegisteredSprites[origSprite.GetInstanceID()] = clip;
            AnimatedPortraitDriver drv = sr.GetComponent<AnimatedPortraitDriver>();
            if (drv != null && object.ReferenceEquals(drv.Clip, clip))
            {
                return true;
            }
            if (drv == null)
            {
                drv = sr.gameObject.AddComponent<AnimatedPortraitDriver>();
            }
            drv.ConfigureSpriteRenderer(sr, origSprite, clip);
            if (Plugin.Log != null)
            {
                Plugin.Log.LogInfo(
                    "Attached 3D AnimatedPortraitDriver (Direct SpriteRenderer) on " +
                    sr.gameObject.name + " for " + clip.Prefix +
                    " (origSprite=" + origSprite.name + ")");
            }
            return true;
        }

        public static void RegisterLocalSprite(string skinAssetName, Sprite origSprite)
        {
            if (origSprite == null || string.IsNullOrEmpty(skinAssetName))
            {
                return;
            }
            PortraitAnimRule rule;
            if (!TriggerConfig.TryGetPortraitAnim(skinAssetName, out rule))
            {
                return;
            }
            string prefix = TriggerConfig.NormalizeSkinPrefix(skinAssetName);
            AnimatedPortraitClip clip = GetOrLoadClip(prefix, rule, origSprite);
            if (clip == null)
            {
                return;
            }
            RegisteredSprites[origSprite.GetInstanceID()] = clip;
            ScanAndAttach();
        }

        private static readonly HashSet<string> LoggedMissingFiles =
            new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        private static AnimatedPortraitClip GetOrLoadClip(
            string prefix,
            PortraitAnimRule rule,
            Sprite origSprite)
        {
            if (string.IsNullOrEmpty(rule.FilePath) || !File.Exists(rule.FilePath))
            {
                string warnKey = prefix + "|" + (rule.FilePath ?? string.Empty);
                if (Plugin.Log != null && LoggedMissingFiles.Add(warnKey))
                {
                    Plugin.Log.LogWarning(
                        "3D portrait animation sheet missing or inaccessible for " + prefix +
                        ": " + (rule.FilePath ?? "<empty>"));
                }
                return null;
            }

            DateTime writeUtc;
            try
            {
                writeUtc = File.GetLastWriteTimeUtc(rule.FilePath);
            }
            catch
            {
                return null;
            }

            float origPpu = origSprite != null && origSprite.pixelsPerUnit > 0.01f
                ? origSprite.pixelsPerUnit
                : 256f;
            float origW = origSprite != null && origSprite.rect.width > 1f
                ? origSprite.rect.width
                : 1024f;
            string cacheKey = string.Format(
                CultureInfo.InvariantCulture,
                "{0}|{1}|{2}x{3}x{4}|{5:F2}|{6:F2}|{7:F1}",
                prefix,
                rule.FilePath,
                rule.Cols,
                rule.Rows,
                rule.FrameCount,
                rule.Fps,
                origPpu,
                origW);

            AnimatedPortraitClip cached;
            if (CachedClips.TryGetValue(cacheKey, out cached))
            {
                if (cached.IsAlive() && cached.FileWriteUtc == writeUtc)
                {
                    cached.Touch();
                    return cached;
                }
                CachedClips.Remove(cacheKey);
                RemoveRegisteredClipRefs(cached);
                if (cached != null)
                {
                    cached.DisposeResources();
                }
            }

            try
            {
                bool fromPreheat = false;
                byte[] pngBytes = TryConsumePreloadedBytes(rule.FilePath, writeUtc);
                if (pngBytes != null)
                {
                    fromPreheat = true;
                }
                else
                {
                    pngBytes = File.ReadAllBytes(rule.FilePath);
                }
                Texture2D tex = new Texture2D(2, 2, TextureFormat.RGBA32, false);
                tex.name = "BazaarSpineTrigger/anim_sheet_" + prefix;
                if (!SpineAnimationHelper.LoadImageIntoTexture(tex, pngBytes))
                {
                    if (Plugin.Log != null && LoggedMissingFiles.Add("decode|" + rule.FilePath))
                    {
                        Plugin.Log.LogWarning(
                            "Failed to decode 3D portrait animation PNG for " + prefix +
                            ": " + rule.FilePath);
                    }
                    UnityEngine.Object.Destroy(tex);
                    return null;
                }
                tex.wrapMode = TextureWrapMode.Clamp;
                tex.filterMode = FilterMode.Bilinear;
                tex.Apply(false, false);
                SpineAnimationHelper.KeepAlive(tex);

                int cellW = tex.width / rule.Cols;
                int cellH = tex.height / rule.Rows;
                if (cellW < 16 || cellH < 16)
                {
                    UnityEngine.Object.Destroy(tex);
                    return null;
                }

                float framePpu = origPpu * ((float)cellW / origW);
                Sprite[] frames = new Sprite[rule.FrameCount];
                for (int i = 0; i < rule.FrameCount; i++)
                {
                    int col = i % rule.Cols;
                    int row = i / rule.Cols;
                    int px = col * cellW;
                    int py = tex.height - (row + 1) * cellH;
                    Sprite sp = Sprite.Create(
                        tex,
                        new Rect(px, py, cellW, cellH),
                        new Vector2(0.5f, 0.5f),
                        framePpu,
                        0,
                        SpriteMeshType.FullRect);
                    sp.name = "BazaarSpineTrigger/anim_portrait_" + prefix + "_" + i;
                    SpineAnimationHelper.KeepAlive(sp);
                    frames[i] = sp;
                }

                AnimatedPortraitClip clip = new AnimatedPortraitClip();
                clip.Prefix = prefix;
                clip.FilePath = rule.FilePath;
                clip.FileWriteUtc = writeUtc;
                clip.Texture = tex;
                clip.Frames = frames;
                clip.Fps = rule.Fps;
                clip.Touch();
                CachedClips[cacheKey] = clip;
                EvictOldestClipsIfNeeded(cacheKey);

                if (Plugin.Log != null)
                {
                    Plugin.Log.LogInfo(string.Format(
                        CultureInfo.InvariantCulture,
                        "Loaded 3D animated portrait sheet for {0}: {1}x{2} -> {3} frames ({4}x{5}) @ {6:F2} fps (ppu={7:F2}, preheat={8})",
                        prefix,
                        tex.width,
                        tex.height,
                        rule.FrameCount,
                        cellW,
                        cellH,
                        rule.Fps,
                        framePpu,
                        fromPreheat));
                }
                return clip;
            }
            catch (Exception ex)
            {
                if (Plugin.Log != null)
                {
                    Plugin.Log.LogWarning(
                        "Failed loading animated portrait sheet for " + prefix + ": " + ex.Message);
                }
                return null;
            }
        }

        private static bool IsOpponentTransform(Transform tr)
        {
            Transform cur = tr;
            while (cur != null)
            {
                string n = cur.gameObject.name;
                if (!string.IsNullOrEmpty(n) &&
                    (string.Equals(n, "OpponentBoardAnchor", StringComparison.Ordinal) ||
                     n.IndexOf("OpponentPortrait", StringComparison.Ordinal) >= 0))
                {
                    return true;
                }
                cur = cur.parent;
            }
            return false;
        }

        private static void EnsureUiImageBindings()
        {
            if (_checkedUiImageType)
            {
                return;
            }
            _checkedUiImageType = true;
            _uiImageType = AccessTools.TypeByName("UnityEngine.UI.Image");
            if (_uiImageType != null)
            {
                _uiImageSpriteProp = AccessTools.Property(_uiImageType, "sprite");
            }
        }

        public static void ScanAndAttach()
        {
            if (RegisteredSprites.Count == 0)
            {
                return;
            }

            try
            {
                UnityEngine.Object[] srs = UnityObjectHelper.FindSceneObjects(typeof(SpriteRenderer));
                if (srs != null)
                {
                    foreach (UnityEngine.Object obj in srs)
                    {
                        SpriteRenderer sr = obj as SpriteRenderer;
                        if (sr == null || sr.sprite == null || IsOpponentTransform(sr.transform))
                        {
                            continue;
                        }
                        AnimatedPortraitClip clip;
                        if (!RegisteredSprites.TryGetValue(sr.sprite.GetInstanceID(), out clip))
                        {
                            continue;
                        }
                        AnimatedPortraitDriver drv = sr.GetComponent<AnimatedPortraitDriver>();
                        if (drv != null && object.ReferenceEquals(drv.Clip, clip))
                        {
                            continue;
                        }
                        if (drv == null)
                        {
                            drv = sr.gameObject.AddComponent<AnimatedPortraitDriver>();
                        }
                        drv.ConfigureSpriteRenderer(sr, sr.sprite, clip);
                        if (Plugin.Log != null)
                        {
                            Plugin.Log.LogInfo(
                                "Attached 3D AnimatedPortraitDriver (SpriteRenderer) on " +
                                sr.gameObject.name + " for " + clip.Prefix);
                        }
                    }
                }

                EnsureUiImageBindings();
                if (_uiImageType != null && _uiImageSpriteProp != null)
                {
                    UnityEngine.Object[] imgs = UnityObjectHelper.FindSceneObjects(_uiImageType);
                    if (imgs != null)
                    {
                        foreach (UnityEngine.Object obj in imgs)
                        {
                            Component img = obj as Component;
                            if (img == null || IsOpponentTransform(img.transform))
                            {
                                continue;
                            }
                            Sprite sp = _uiImageSpriteProp.GetValue(img, null) as Sprite;
                            if (sp == null)
                            {
                                continue;
                            }
                            AnimatedPortraitClip clip;
                            if (!RegisteredSprites.TryGetValue(sp.GetInstanceID(), out clip))
                            {
                                continue;
                            }
                            AnimatedPortraitDriver drv = img.GetComponent<AnimatedPortraitDriver>();
                            if (drv != null && object.ReferenceEquals(drv.Clip, clip))
                            {
                                continue;
                            }
                            if (drv == null)
                            {
                                drv = img.gameObject.AddComponent<AnimatedPortraitDriver>();
                            }
                            drv.ConfigureUiImage(img, _uiImageSpriteProp, sp, clip);
                            if (Plugin.Log != null)
                            {
                                Plugin.Log.LogInfo(
                                    "Attached 3D AnimatedPortraitDriver (UI.Image) on " +
                                    img.gameObject.name + " for " + clip.Prefix);
                            }
                        }
                    }
                }
            }
            catch (Exception ex)
            {
                if (Plugin.Log != null)
                {
                    Plugin.Log.LogWarning("AnimatedPortraitHelper scan error: " + ex.Message);
                }
            }
        }
    }

    [HarmonyPatch]
    internal static class LocalHeroBoardPortraitPatch
    {
        private static Type _boardBuilderType;

        private static bool Prepare()
        {
            _boardBuilderType = AccessTools.TypeByName("BoardBuilder");
            return TargetMethod() != null;
        }

        private static MethodBase TargetMethod()
        {
            return _boardBuilderType == null
                ? null
                : AccessTools.Method(_boardBuilderType, "LoadHeroPortraitAsync");
        }

        [HarmonyPriority(Priority.Last)]
        private static void Postfix(object[] __args, object __result)
        {
            if (__result == null || TriggerConfig.PortraitAnimRuleCount == 0)
            {
                return;
            }
            UnityEngine.Object skinObj =
                __args != null && __args.Length > 0 ? (__args[0] as UnityEngine.Object) : null;
            string skinName = skinObj == null ? string.Empty : skinObj.name;
            if (string.IsNullOrEmpty(skinName))
            {
                return;
            }
            PortraitAnimRule rule;
            if (!TriggerConfig.TryGetPortraitAnim(skinName, out rule))
            {
                return;
            }
            Plugin.RunDelayed(WaitForHeroPortraitAndAttach(__result, skinName));
        }

        private static IEnumerator WaitForHeroPortraitAndAttach(object taskObj, string skinName)
        {
            PropertyInfo isCompletedProp = AccessTools.Property(taskObj.GetType(), "IsCompleted");
            PropertyInfo isFaultedProp = AccessTools.Property(taskObj.GetType(), "IsFaulted");
            PropertyInfo isCanceledProp = AccessTools.Property(taskObj.GetType(), "IsCanceled");
            PropertyInfo resultProp = AccessTools.Property(taskObj.GetType(), "Result");
            if (isCompletedProp == null || resultProp == null)
            {
                yield break;
            }

            for (int frame = 0; frame < 300; frame++)
            {
                bool completed = false;
                try
                {
                    completed = Convert.ToBoolean(isCompletedProp.GetValue(taskObj, null));
                }
                catch
                {
                    yield break;
                }
                if (completed)
                {
                    break;
                }
                yield return null;
            }

            Component ec = null;
            try
            {
                if (!Convert.ToBoolean(isCompletedProp.GetValue(taskObj, null)))
                {
                    yield break;
                }
                if (isFaultedProp != null && Convert.ToBoolean(isFaultedProp.GetValue(taskObj, null)))
                {
                    yield break;
                }
                if (isCanceledProp != null && Convert.ToBoolean(isCanceledProp.GetValue(taskObj, null)))
                {
                    yield break;
                }
                ec = resultProp.GetValue(taskObj, null) as Component;
            }
            catch (Exception ex)
            {
                if (Plugin.Log != null)
                {
                    Plugin.Log.LogWarning("LocalHeroBoardPortraitPatch task read failed: " + ex.Message);
                }
                yield break;
            }

            if (ec == null)
            {
                yield break;
            }

            FieldInfo portraitField = AccessTools.Field(ec.GetType(), "portrait");
            if (portraitField == null)
            {
                yield break;
            }

            int nonCustomFrames = 0;
            for (int frame = 0; frame < 240; frame++)
            {
                if (ec == null)
                {
                    yield break;
                }
                SpriteRenderer sr = portraitField.GetValue(ec) as SpriteRenderer;
                if (sr != null && sr.sprite != null)
                {
                    bool isCustomName = string.Equals(
                        sr.sprite.name,
                        "BazaarSkinManager/portrait_gameplay",
                        StringComparison.Ordinal);
                    if (isCustomName || nonCustomFrames >= 25)
                    {
                        AnimatedPortraitHelper.AttachToSpriteRenderer(skinName, sr);
                        yield break;
                    }
                    nonCustomFrames++;
                }
                yield return null;
            }
        }
    }

    [HarmonyPatch]
    internal static class LocalAnimatedPortraitPatch
    {
        private const string SkinTypeName =
            "TheBazaar.Assets.Scripts.ScriptableObjectsScripts.SkinAssetDataSO";

        private static Type _skinType;

        private static bool Prepare()
        {
            _skinType = AccessTools.TypeByName(SkinTypeName);
            return TargetMethod() != null;
        }

        private static MethodBase TargetMethod()
        {
            return _skinType == null
                ? null
                : AccessTools.Method(_skinType, "GenerateEncounterData");
        }

        [HarmonyPriority(Priority.Last)]
        private static void Postfix(object __instance, object __result)
        {
            if (__instance == null || __result == null || TriggerConfig.PortraitAnimRuleCount == 0)
            {
                return;
            }
            UnityEngine.Object skinObj = __instance as UnityEngine.Object;
            string skinName = skinObj == null ? string.Empty : skinObj.name;
            if (string.IsNullOrEmpty(skinName))
            {
                return;
            }
            PortraitAnimRule rule;
            if (!TriggerConfig.TryGetPortraitAnim(skinName, out rule))
            {
                return;
            }

            // GenerateEncounterData returns Task<EncounterAssetDataSO>.
            PropertyInfo isCompletedProp = AccessTools.Property(__result.GetType(), "IsCompleted");
            PropertyInfo resultProp = AccessTools.Property(__result.GetType(), "Result");
            if (isCompletedProp != null && resultProp != null)
            {
                Plugin.RunDelayed(WaitForEncounterDataAndRegister(__result, skinName));
                return;
            }

            TryRegisterFromEncounterData(__result, skinName);
        }

        private static IEnumerator WaitForEncounterDataAndRegister(object taskObj, string skinName)
        {
            PropertyInfo isCompletedProp = AccessTools.Property(taskObj.GetType(), "IsCompleted");
            PropertyInfo isFaultedProp = AccessTools.Property(taskObj.GetType(), "IsFaulted");
            PropertyInfo isCanceledProp = AccessTools.Property(taskObj.GetType(), "IsCanceled");
            PropertyInfo resultProp = AccessTools.Property(taskObj.GetType(), "Result");
            if (isCompletedProp == null || resultProp == null)
            {
                yield break;
            }

            for (int frame = 0; frame < 240; frame++)
            {
                bool completed = false;
                try
                {
                    completed = Convert.ToBoolean(isCompletedProp.GetValue(taskObj, null));
                }
                catch
                {
                    yield break;
                }
                if (completed)
                {
                    break;
                }
                yield return null;
            }

            // Yield one extra frame so any sibling Task wrapper finishes mutating encounterData.
            yield return null;

            try
            {
                if (!Convert.ToBoolean(isCompletedProp.GetValue(taskObj, null)))
                {
                    yield break;
                }
                if (isFaultedProp != null && Convert.ToBoolean(isFaultedProp.GetValue(taskObj, null)))
                {
                    yield break;
                }
                if (isCanceledProp != null && Convert.ToBoolean(isCanceledProp.GetValue(taskObj, null)))
                {
                    yield break;
                }
                object encounterData = resultProp.GetValue(taskObj, null);
                TryRegisterFromEncounterData(encounterData, skinName);
            }
            catch (Exception ex)
            {
                if (Plugin.Log != null)
                {
                    Plugin.Log.LogWarning("LocalAnimatedPortraitPatch async wait failed: " + ex.Message);
                }
            }
        }

        private static void TryRegisterFromEncounterData(object encounterData, string skinName)
        {
            if (encounterData == null)
            {
                return;
            }
            try
            {
                FieldInfo portraitField = AccessTools.Field(encounterData.GetType(), "portraitTextureReference");
                if (portraitField == null)
                {
                    return;
                }
                Sprite sprite = portraitField.GetValue(encounterData) as Sprite;
                if (sprite == null ||
                    !string.Equals(sprite.name, "BazaarSkinManager/portrait_gameplay", StringComparison.Ordinal))
                {
                    // Only animate portraits explicitly replaced for the proven local player
                    return;
                }
                AnimatedPortraitHelper.RegisterLocalSprite(skinName, sprite);
            }
            catch (Exception ex)
            {
                if (Plugin.Log != null)
                {
                    Plugin.Log.LogWarning("LocalAnimatedPortraitPatch failed: " + ex.Message);
                }
            }
        }
    }
}
