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
        private Func<Sprite> _uiSpriteGetter;
        private Action<Sprite> _uiSpriteSetter;
        private Sprite _origSprite;
        private Sprite _lastAssigned;
        private AnimatedPortraitClip _clip;
        private float _elapsed;
        private int _lastFrameIndex = -1;

        public AnimatedPortraitClip Clip
        {
            get { return _clip; }
        }

        public void ConfigureSpriteRenderer(SpriteRenderer sr, Sprite origSprite, AnimatedPortraitClip clip)
        {
            _spriteRenderer = sr;
            _uiImage = null;
            _uiImageSpriteProp = null;
            _uiSpriteGetter = null;
            _uiSpriteSetter = null;
            _origSprite = origSprite;
            _clip = clip;
            _lastAssigned = null;
            _lastFrameIndex = -1;
            _elapsed = 0f;
            ApplyFrame(0);
        }

        public void ConfigureUiImage(Component img, PropertyInfo spriteProp, Sprite origSprite, AnimatedPortraitClip clip)
        {
            _spriteRenderer = null;
            _uiImage = img;
            _uiImageSpriteProp = spriteProp;
            _uiSpriteGetter = null;
            _uiSpriteSetter = null;
            if (img != null && spriteProp != null)
            {
                try
                {
                    MethodInfo gm = spriteProp.GetGetMethod(true);
                    if (gm != null)
                    {
                        _uiSpriteGetter = Delegate.CreateDelegate(typeof(Func<Sprite>), img, gm, false) as Func<Sprite>;
                    }
                    MethodInfo sm = spriteProp.GetSetMethod(true);
                    if (sm != null)
                    {
                        _uiSpriteSetter = Delegate.CreateDelegate(typeof(Action<Sprite>), img, sm, false) as Action<Sprite>;
                    }
                }
                catch
                {
                }
            }
            _origSprite = origSprite;
            _clip = clip;
            _lastAssigned = null;
            _lastFrameIndex = -1;
            _elapsed = 0f;
            ApplyFrame(0);
        }

        private Sprite GetCurrentSprite()
        {
            if (_spriteRenderer != null)
            {
                return _spriteRenderer.sprite;
            }
            if (_uiSpriteGetter != null)
            {
                return _uiSpriteGetter();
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
            else if (_uiSpriteSetter != null)
            {
                _uiSpriteSetter(s);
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
            int wrapped = index % _clip.Frames.Length;
            Sprite target = _clip.Frames[wrapped];
            if (target != null && !object.ReferenceEquals(target, _lastAssigned))
            {
                SetCurrentSprite(target);
                _lastAssigned = target;
            }
            _lastFrameIndex = wrapped;
        }

        private void Update()
        {
            if (_clip == null)
            {
                return;
            }
            if (!_clip.IsAlive())
            {
                if (_origSprite != null)
                {
                    SetCurrentSprite(_origSprite);
                }
                _clip = null;
                _lastAssigned = null;
                _lastFrameIndex = -1;
                return;
            }
            if (_spriteRenderer == null && _uiImage == null)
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
            int wrapped = idx % _clip.Frames.Length;
            if (wrapped == _lastFrameIndex)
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

            ApplyFrame(wrapped);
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
        private static float _scanUntilTime;

        public static bool HasRegisteredSprites
        {
            get { return RegisteredSprites.Count > 0; }
        }

        public static bool ShouldScan
        {
            get { return RegisteredSprites.Count > 0 && Time.unscaledTime <= _scanUntilTime; }
        }

        public static void OnSceneLoaded()
        {
            RegisteredSprites.Clear();
            _scanUntilTime = 0f;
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
            _scanUntilTime = Time.unscaledTime + 10.0f;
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
                if (!SpineAnimationHelper.LoadImageIntoTexture(tex, pngBytes, true))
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

        internal static bool IsOpponentTransform(Transform tr)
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
                        LiveSpinePortraitDriver liveDrv = sr.GetComponent<LiveSpinePortraitDriver>();
                        if (liveDrv != null && liveDrv.IsHealthy)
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
            if (__result == null ||
                (TriggerConfig.PortraitAnimRuleCount == 0 && TriggerConfig.LivePortraitRuleCount == 0))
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
            LivePortraitRule liveRule;
            PortraitAnimRule animRule;
            if (!TriggerConfig.TryGetLivePortrait(skinName, out liveRule) &&
                !TriggerConfig.TryGetPortraitAnim(skinName, out animRule))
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

            float taskDeadline = Time.unscaledTime + 5.0f;
            while (Time.unscaledTime < taskDeadline)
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

            float spriteDeadline = Time.unscaledTime + 4.0f;
            float firstNonCustomAt = -1f;
            while (Time.unscaledTime < spriteDeadline)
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
                    if (isCustomName)
                    {
                        LiveSpinePortraitHelper.AttachToSpriteRenderer(skinName, sr);
                        yield break;
                    }
                    if (firstNonCustomAt < 0f)
                    {
                        firstNonCustomAt = Time.unscaledTime;
                    }
                    else if ((Time.unscaledTime - firstNonCustomAt) >= 0.45f)
                    {
                        LiveSpinePortraitHelper.AttachToSpriteRenderer(skinName, sr);
                        yield break;
                    }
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
            // Skip loading legacy 256px sprite sheet when LiveSpinePortrait handles this skin
            LivePortraitRule liveRule;
            if (TriggerConfig.TryGetLivePortrait(skinName, out liveRule))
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

            float encDeadline = Time.unscaledTime + 4.0f;
            while (Time.unscaledTime < encDeadline)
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
