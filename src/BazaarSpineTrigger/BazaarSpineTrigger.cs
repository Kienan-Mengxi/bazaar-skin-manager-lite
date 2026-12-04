using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Text.RegularExpressions;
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
        public const string PluginVersion = "1.4.0";

        internal static BepInEx.Logging.ManualLogSource Log;
        internal static Plugin Instance;

        private Harmony _harmony;
        private Behaviour _fallbackAudioListener;
        private bool _loggedFallbackAudioListener;
        private float _nextAudioListenerCheck;
        private float _nextConfigHotReloadCheck;

        private void Awake()
        {
            Instance = this;
            Log = Logger;
            TriggerConfig.ReloadIfNeeded();
            SceneManager.sceneLoaded += OnSceneLoaded;
            EnsureAudioListener();

            _harmony = new Harmony(PluginGuid);
            try
            {
                _harmony.PatchAll(typeof(Plugin).Assembly);
                Logger.LogInfo(
                    "BazaarSpineTrigger v" + PluginVersion + " ready (" + TriggerConfig.RuleCount +
                    " PvP rule(s), " + TriggerConfig.SceneRuleCount +
                    " scene rule(s), autoNormalize=" + TriggerConfig.AutoNormalizeScenes +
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
                }
            }
        }

        private void OnSceneLoaded(Scene scene, LoadSceneMode mode)
        {
            EnsureAudioListener();
        }

        private void OnDestroy()
        {
            SceneManager.sceneLoaded -= OnSceneLoaded;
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
                UnityEngine.Object[] all = UnityEngine.Object.FindObjectsOfType(listenerType);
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

    internal static class TriggerConfig
    {
        private static readonly object Sync = new object();
        private static readonly Dictionary<string, string> Rules =
            new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        private static readonly Dictionary<string, ScenePlacementRule> SceneRules =
            new Dictionary<string, ScenePlacementRule>(StringComparer.OrdinalIgnoreCase);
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
                        (Rules.Count > 0 || SceneRules.Count > 0 || ActivePrefixes.Count > 0 || _pvpPlayerOnly);
                    if (_loadedOnce)
                    {
                        Rules.Clear();
                        SceneRules.Clear();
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

        private static void KeepAlive(UnityEngine.Object obj)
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

        private static bool LoadImageIntoTexture(Texture2D tex, byte[] pngBytes)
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

            Vector3 newScale = new Vector3(
                anchor.OrigLocalScale.x * finalMult,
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
                "{0}|{1}|{2:F3}|{3:F2}|{4:F2}|{5:F3}",
                anchor.Prefix,
                anchor.PlacementName,
                baseMult,
                rule.OffsetX,
                rule.OffsetY,
                rule.ScaleMultiplier);
            if (!string.Equals(anchor.LastLoggedKey, logKey, StringComparison.Ordinal))
            {
                anchor.LastLoggedKey = logKey;
                if (Plugin.Log != null)
                {
                    Plugin.Log.LogInfo(string.Format(
                        CultureInfo.InvariantCulture,
                        "ScenePlacement {0}.{1}: origPos=({2:F2},{3:F2}) origScale={4:F4} norm={5:F3} user=({6:F1},{7:F1},{8:F2}x) -> pos=({9:F2},{10:F2}) scale={11:F4}",
                        anchor.Prefix,
                        anchor.PlacementName,
                        anchor.OrigLocalPosition.x,
                        anchor.OrigLocalPosition.y,
                        anchor.OrigLocalScale.y,
                        baseMult,
                        rule.OffsetX,
                        rule.OffsetY,
                        rule.ScaleMultiplier,
                        newPos.x,
                        newPos.y,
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
}
