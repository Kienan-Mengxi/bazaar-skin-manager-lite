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

    internal struct LivePortraitRule
    {
        public string SkelDir;
        public string Animation;
        public float RxNorm;
        public float RyNorm;
        public float PpuNorm;
        public float OffsetX;
        public float OffsetY;
        public float Scale;
        public string[] HideSlots;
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
        private static readonly Dictionary<string, LivePortraitRule> LivePortraitRules =
            new Dictionary<string, LivePortraitRule>(StringComparer.OrdinalIgnoreCase);
        private static readonly HashSet<string> ActivePrefixes =
            new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        private static DateTime _lastWriteUtc = DateTime.MinValue;
        private static long _lastStatCheckTicks;
        private static int _generation;
        private static bool _loadedOnce;
        private static bool _pvpPlayerOnly;
        private static bool _autoNormalizeScenes = true;
        private static bool _livePortraitEnabled = true;
        private static string _origDir = string.Empty;

        private const long StatThrottleTicks = 300 * TimeSpan.TicksPerMillisecond;

        public static int Generation
        {
            get
            {
                lock (Sync)
                {
                    return _generation;
                }
            }
        }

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

        public static int LivePortraitRuleCount
        {
            get
            {
                lock (Sync)
                {
                    return LivePortraitRules.Count;
                }
            }
        }

        public static bool LivePortraitEnabled
        {
            get
            {
                ReloadIfNeeded();
                lock (Sync)
                {
                    return _livePortraitEnabled;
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
                    LivePortraitRules.Count > 0 ||
                    (_autoNormalizeScenes && ActivePrefixes.Count > 0);
            }
        }

        public static string TryCanonicalSkinToken(string raw)
        {
            if (string.IsNullOrEmpty(raw))
            {
                return string.Empty;
            }
            string s = raw.Trim();
            for (int i = 0; i + 4 <= s.Length; i++)
            {
                if (char.IsLetter(s[i]) && char.IsLetter(s[i + 1]) && char.IsLetter(s[i + 2]) &&
                    (s[i + 3] == '_' || s[i + 3] == ' '))
                {
                    string code = s.Substring(i, 3).ToUpperInvariant();
                    if (code != "VAN" && code != "PYG" && code != "DOO" && code != "MAK" &&
                        code != "STE" && code != "JUL" && code != "KAR" && code != "DRA")
                    {
                        continue;
                    }
                    int idx = i + 4;
                    while (idx < s.Length && (s[idx] == '_' || s[idx] == ' '))
                    {
                        idx++;
                    }
                    int numStart = idx;
                    while (idx < s.Length && char.IsDigit(s[idx]))
                    {
                        idx++;
                    }
                    if (idx > numStart && idx - numStart <= 2)
                    {
                        int num = int.Parse(s.Substring(numStart, idx - numStart), CultureInfo.InvariantCulture);
                        char varChar = 'a';
                        if (idx < s.Length && char.IsLetter(s[idx]))
                        {
                            if (idx + 1 == s.Length || !char.IsLetterOrDigit(s[idx + 1]))
                            {
                                varChar = char.ToLowerInvariant(s[idx]);
                            }
                        }
                        return code + "_" + num.ToString("D2", CultureInfo.InvariantCulture) + varChar;
                    }
                }
            }
            return string.Empty;
        }

        public static bool PrefixesEquivalent(string a, string b)
        {
            if (string.IsNullOrEmpty(a) || string.IsNullOrEmpty(b))
            {
                return false;
            }
            string na = NormalizePrefix(a);
            string nb = NormalizePrefix(b);
            if (string.Equals(na, nb, StringComparison.OrdinalIgnoreCase))
            {
                return true;
            }
            string ca = TryCanonicalSkinToken(na);
            string cb = TryCanonicalSkinToken(nb);
            return !string.IsNullOrEmpty(ca) &&
                string.Equals(ca, cb, StringComparison.OrdinalIgnoreCase);
        }

        public static bool IsManagedPrefix(string prefix)
        {
            if (string.IsNullOrEmpty(prefix))
            {
                return false;
            }
            ReloadIfNeeded();
            string norm = NormalizePrefix(prefix);
            string canon = TryCanonicalSkinToken(norm);
            lock (Sync)
            {
                if (ActivePrefixes.Contains(norm) || Rules.ContainsKey(norm))
                {
                    return true;
                }
                if (!string.IsNullOrEmpty(canon))
                {
                    foreach (string active in ActivePrefixes)
                    {
                        if (string.Equals(TryCanonicalSkinToken(active), canon, StringComparison.OrdinalIgnoreCase))
                        {
                            return true;
                        }
                    }
                    foreach (string ruleKey in Rules.Keys)
                    {
                        if (string.Equals(TryCanonicalSkinToken(ruleKey), canon, StringComparison.OrdinalIgnoreCase))
                        {
                            return true;
                        }
                    }
                }
                string needle = norm + "|";
                foreach (string key in SceneRules.Keys)
                {
                    if (key.StartsWith(needle, StringComparison.OrdinalIgnoreCase))
                    {
                        return true;
                    }
                    if (!string.IsNullOrEmpty(canon))
                    {
                        int bar = key.IndexOf('|');
                        if (bar > 0 && string.Equals(
                            TryCanonicalSkinToken(key.Substring(0, bar)),
                            canon,
                            StringComparison.OrdinalIgnoreCase))
                        {
                            return true;
                        }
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
            string cleanScene = sceneName.Trim();
            string composite = norm + "|" + cleanScene;
            string canon = TryCanonicalSkinToken(norm);
            lock (Sync)
            {
                if (SceneRules.TryGetValue(composite, out rule))
                {
                    return true;
                }
                if (!string.IsNullOrEmpty(canon))
                {
                    string sceneSuffix = "|" + cleanScene;
                    foreach (KeyValuePair<string, ScenePlacementRule> kv in SceneRules)
                    {
                        if (!kv.Key.EndsWith(sceneSuffix, StringComparison.OrdinalIgnoreCase))
                        {
                            continue;
                        }
                        string kPrefix = kv.Key.Substring(0, kv.Key.Length - sceneSuffix.Length);
                        if (string.Equals(TryCanonicalSkinToken(kPrefix), canon, StringComparison.OrdinalIgnoreCase))
                        {
                            rule = kv.Value;
                            return true;
                        }
                    }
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
            string canon = TryCanonicalSkinToken(skinAssetName);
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
                    if (!string.IsNullOrEmpty(canon) &&
                        string.Equals(TryCanonicalSkinToken(kv.Key), canon, StringComparison.OrdinalIgnoreCase))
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

        public static bool TryGetLivePortrait(string skinAssetName, out LivePortraitRule rule)
        {
            rule = default(LivePortraitRule);
            if (string.IsNullOrEmpty(skinAssetName))
            {
                return false;
            }
            ReloadIfNeeded();
            string norm = NormalizeSkinPrefix(skinAssetName);
            string canon = TryCanonicalSkinToken(skinAssetName);
            lock (Sync)
            {
                if (!_livePortraitEnabled || LivePortraitRules.Count == 0)
                {
                    return false;
                }
                if (LivePortraitRules.TryGetValue(norm, out rule))
                {
                    return !string.IsNullOrEmpty(rule.SkelDir);
                }
                foreach (KeyValuePair<string, LivePortraitRule> kv in LivePortraitRules)
                {
                    if (skinAssetName.IndexOf(kv.Key, StringComparison.OrdinalIgnoreCase) >= 0)
                    {
                        rule = kv.Value;
                        return !string.IsNullOrEmpty(rule.SkelDir);
                    }
                    if (!string.IsNullOrEmpty(canon) &&
                        string.Equals(TryCanonicalSkinToken(kv.Key), canon, StringComparison.OrdinalIgnoreCase))
                    {
                        rule = kv.Value;
                        return !string.IsNullOrEmpty(rule.SkelDir);
                    }
                }
            }
            return false;
        }

        private static bool TryParseLivePortraitValue(string val, out LivePortraitRule rule)
        {
            rule = default(LivePortraitRule);
            if (string.IsNullOrEmpty(val))
            {
                return false;
            }
            // Format: skel_dir|anim|rx_norm|ry_norm|ppu_norm[|offset_x|offset_y|scale[|hide_slots_csv]]
            string[] parts = val.Split('|');
            if (parts.Length < 5)
            {
                return false;
            }
            string skelDir = parts[0].Trim();
            string anim = parts[1].Trim();
            float rxNorm;
            float ryNorm;
            float ppuNorm;
            if (string.IsNullOrEmpty(skelDir) ||
                !float.TryParse(parts[2].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out rxNorm) ||
                !float.TryParse(parts[3].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out ryNorm) ||
                !float.TryParse(parts[4].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out ppuNorm))
            {
                return false;
            }
            if (float.IsNaN(rxNorm) || float.IsInfinity(rxNorm) ||
                float.IsNaN(ryNorm) || float.IsInfinity(ryNorm) ||
                float.IsNaN(ppuNorm) || float.IsInfinity(ppuNorm) ||
                ppuNorm <= 1e-6f || ppuNorm > 1.0f)
            {
                return false;
            }

            float offsetX = 0f;
            float offsetY = 0f;
            float scale = 1f;
            if (parts.Length >= 8)
            {
                float parsedX;
                float parsedY;
                float parsedScale;
                if (float.TryParse(parts[5].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out parsedX) &&
                    !float.IsNaN(parsedX) && !float.IsInfinity(parsedX))
                {
                    offsetX = Math.Max(-1024f, Math.Min(1024f, parsedX));
                }
                if (float.TryParse(parts[6].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out parsedY) &&
                    !float.IsNaN(parsedY) && !float.IsInfinity(parsedY))
                {
                    offsetY = Math.Max(-1024f, Math.Min(1024f, parsedY));
                }
                if (float.TryParse(parts[7].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out parsedScale) &&
                    !float.IsNaN(parsedScale) && !float.IsInfinity(parsedScale))
                {
                    scale = Math.Max(0.1f, Math.Min(4.0f, parsedScale));
                }
            }

            string[] hideSlots = null;
            if (parts.Length >= 9 && !string.IsNullOrEmpty(parts[8]))
            {
                string[] rawSlots = parts[8].Split(new[] { ',' }, StringSplitOptions.RemoveEmptyEntries);
                List<string> cleaned = new List<string>(rawSlots.Length);
                for (int i = 0; i < rawSlots.Length; i++)
                {
                    string s = rawSlots[i].Trim();
                    if (s.Length > 0)
                    {
                        cleaned.Add(s);
                    }
                }
                if (cleaned.Count > 0)
                {
                    hideSlots = cleaned.ToArray();
                }
            }

            rule.SkelDir = skelDir;
            rule.Animation = string.IsNullOrEmpty(anim) ? "Idle" : anim;
            rule.RxNorm = rxNorm;
            rule.RyNorm = ryNorm;
            rule.PpuNorm = ppuNorm;
            rule.OffsetX = offsetX;
            rule.OffsetY = offsetY;
            rule.Scale = scale;
            rule.HideSlots = hideSlots;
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

        public static bool ReloadIfNeeded(bool force = false)
        {
            string path = ConfigFilePath();
            lock (Sync)
            {
                long nowTicks = DateTime.UtcNow.Ticks;
                if (!force && _loadedOnce && (nowTicks - _lastStatCheckTicks) < StatThrottleTicks)
                {
                    return false;
                }
                _lastStatCheckTicks = nowTicks;

                if (!File.Exists(path))
                {
                    bool hadData = _loadedOnce &&
                        (Rules.Count > 0 || SceneRules.Count > 0 || PortraitAnimRules.Count > 0 || LivePortraitRules.Count > 0 || ActivePrefixes.Count > 0 || _pvpPlayerOnly);
                    if (_loadedOnce)
                    {
                        Rules.Clear();
                        SceneRules.Clear();
                        PortraitAnimRules.Clear();
                        LivePortraitRules.Clear();
                        ActivePrefixes.Clear();
                        _pvpPlayerOnly = false;
                        _autoNormalizeScenes = true;
                        _livePortraitEnabled = true;
                        _origDir = string.Empty;
                    }
                    _loadedOnce = true;
                    _lastWriteUtc = DateTime.MinValue;
                    if (hadData)
                    {
                        _generation++;
                    }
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
                LivePortraitRules.Clear();
                ActivePrefixes.Clear();
                _pvpPlayerOnly = false;
                _autoNormalizeScenes = true;
                _livePortraitEnabled = true;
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
                        else if (string.Equals(key, "@live_portrait_enabled", StringComparison.OrdinalIgnoreCase))
                        {
                            _livePortraitEnabled = ParseBool(val, true);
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
                        else if (key.StartsWith("@live_portrait.", StringComparison.OrdinalIgnoreCase))
                        {
                            string pfx = NormalizeSkinPrefix(key.Substring("@live_portrait.".Length));
                            LivePortraitRule lrule;
                            if (pfx.Length > 0 && TryParseLivePortraitValue(val, out lrule))
                            {
                                LivePortraitRules[pfx] = lrule;
                            }
                        }
                        else if (key.Length > 0 && val.Length > 0 && key[0] != '@')
                        {
                            Rules[key] = val;
                        }
                    }
                    _lastWriteUtc = writeUtc;
                    _loadedOnce = true;
                    _generation++;
                    if (wasLoaded && Plugin.Log != null)
                    {
                        Plugin.Log.LogInfo(
                            "Hot-reloaded bazaar-spine-triggers.cfg (" +
                            SceneRules.Count + " scene rule(s), " +
                            LivePortraitRules.Count + " live portrait(s), " +
                            "autoNormalize=" + _autoNormalizeScenes +
                            ", livePortrait=" + _livePortraitEnabled + ").");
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
            string canon = TryCanonicalSkinToken(prefix);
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
                if (!string.IsNullOrEmpty(canon))
                {
                    foreach (KeyValuePair<string, string> kv in Rules)
                    {
                        if (string.Equals(TryCanonicalSkinToken(kv.Key), canon, StringComparison.OrdinalIgnoreCase))
                        {
                            animationName = kv.Value;
                            return !string.IsNullOrEmpty(animationName);
                        }
                    }
                }
            }
            return false;
        }
    }

}
