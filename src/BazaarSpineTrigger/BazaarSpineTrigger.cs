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
        public const string PluginVersion = "1.3.0";

        internal static BepInEx.Logging.ManualLogSource Log;
        internal static Plugin Instance;

        private Harmony _harmony;
        private Behaviour _fallbackAudioListener;
        private bool _loggedFallbackAudioListener;
        private float _nextAudioListenerCheck;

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
                    "BazaarSpineTrigger ready (" + TriggerConfig.RuleCount +
                    " PvP rule(s), pvpPlayerOnly=" + TriggerConfig.PvpPlayerOnly + ").");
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

    internal static class TriggerConfig
    {
        private static readonly object Sync = new object();
        private static readonly Dictionary<string, string> Rules =
            new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);

        private static DateTime _lastWriteUtc = DateTime.MinValue;
        private static bool _loadedOnce;
        private static bool _pvpPlayerOnly;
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
                return Rules.Count > 0 || _pvpPlayerOnly;
            }
        }

        public static string ConfigFilePath()
        {
            return Path.Combine(Paths.ConfigPath, "bazaar-spine-triggers.cfg");
        }

        public static void ReloadIfNeeded()
        {
            string path = ConfigFilePath();
            lock (Sync)
            {
                if (!File.Exists(path))
                {
                    if (_loadedOnce)
                    {
                        Rules.Clear();
                        _pvpPlayerOnly = false;
                        _origDir = string.Empty;
                    }
                    _loadedOnce = true;
                    _lastWriteUtc = DateTime.MinValue;
                    return;
                }

                DateTime writeUtc = File.GetLastWriteTimeUtc(path);
                if (_loadedOnce && writeUtc == _lastWriteUtc)
                {
                    return;
                }

                Rules.Clear();
                _pvpPlayerOnly = false;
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
                            _pvpPlayerOnly = val == "1" ||
                                string.Equals(val, "true", StringComparison.OrdinalIgnoreCase);
                        }
                        else if (string.Equals(key, "@orig_dir", StringComparison.OrdinalIgnoreCase))
                        {
                            _origDir = val;
                        }
                        else if (key.Length > 0 && val.Length > 0)
                        {
                            Rules[key] = val;
                        }
                    }
                    _lastWriteUtc = writeUtc;
                    _loadedOnce = true;
                }
                catch (Exception ex)
                {
                    if (Plugin.Log != null)
                    {
                        Plugin.Log.LogWarning("Failed reading bazaar-spine-triggers.cfg: " + ex.Message);
                    }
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

        private static bool EnsureBindings()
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

        private static bool IsPvpScreen(object display)
        {
            object placement = _placementField.GetValue(display);
            return placement != null &&
                string.Equals(placement.ToString(), "PvpScreen", StringComparison.Ordinal);
        }

        [HarmonyPriority(Priority.First)]
        private static void Prefix(object __instance)
        {
            if (__instance == null || !TriggerConfig.PvpPlayerOnly)
            {
                return;
            }
            if (!IsPvpScreen(__instance))
            {
                return;
            }

            bool isHero;
            if (!TryResolveOwnership(__instance, out isHero) || isHero)
            {
                return;
            }

            GameObject root = ResolveSkinRoot(__instance);
            if (root == null)
            {
                return;
            }

            SpineAnimationHelper.RestoreOriginalOnOpponentPvpRoot(root);
        }

        [HarmonyPriority(Priority.Last)]
        private static void Postfix(object __instance)
        {
            if (__instance == null || !TriggerConfig.HasAnyFeatureEnabled())
            {
                return;
            }
            if (TriggerConfig.RuleCount == 0 || !IsPvpScreen(__instance))
            {
                return;
            }

            bool isHero;
            if (!TryResolveOwnership(__instance, out isHero) || !isHero)
            {
                return;
            }

            GameObject root = ResolveSkinRoot(__instance);
            if (root == null)
            {
                return;
            }

            SpineAnimationHelper.TriggerOnPvpRoot(root);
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
}
