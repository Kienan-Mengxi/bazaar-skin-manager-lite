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
    internal sealed class ScenePlacementAnchor : MonoBehaviour
    {
        internal static readonly List<ScenePlacementAnchor> ActiveAnchors =
            new List<ScenePlacementAnchor>();

        public bool Captured;
        public Vector3 OrigLocalPosition;
        public Vector3 OrigLocalScale;
        public float ChildScaleYRatio = 1f;
        public GameObject SkinRoot;
        public Transform SkeletonTransform;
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
            Transform checkTr = SkeletonTransform != null ? SkeletonTransform : transform;
            if (checkTr.lossyScale.x < 0f)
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

        private static float GetChildScaleYRatio(Transform anchorTransform, Transform skeletonTransform)
        {
            if (anchorTransform == null || skeletonTransform == null || anchorTransform == skeletonTransform)
            {
                return 1f;
            }
            float prod = 1f;
            Transform cur = skeletonTransform;
            int guard = 0;
            while (cur != null && cur != anchorTransform && guard++ < 16)
            {
                float sy = Math.Abs(cur.localScale.y);
                if (sy > 0.0001f)
                {
                    prod *= sy;
                }
                cur = cur.parent;
            }
            return prod > 0.0001f ? prod : 1f;
        }

        private static float GetMainMenuOrigScaleY(GameObject skinRoot, Type skelType, string prefix)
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
            float fallbackSy = 0f;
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
                float childRatio = GetChildScaleYRatio(target, skeleton.transform);
                ScenePlacementAnchor anchor = target.GetComponent<ScenePlacementAnchor>();
                float sy = (anchor != null && anchor.Captured)
                    ? Math.Abs(anchor.OrigLocalScale.y) * childRatio
                    : Math.Abs(target.localScale.y) * childRatio;
                if (sy <= 0.001f)
                {
                    continue;
                }
                if (!string.IsNullOrEmpty(prefix))
                {
                    UnityEngine.Object dataAsset = SpineAnimationHelper.GetSkeletonDataAsset(skeleton);
                    if (dataAsset != null && TriggerConfig.PrefixesEquivalent(dataAsset.name, prefix))
                    {
                        return sy;
                    }
                }
                if (fallbackSy <= 0f)
                {
                    fallbackSy = sy;
                }
            }
            return fallbackSy;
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

            foreach (Component skeleton in skeletons)
            {
                if (skeleton == null)
                {
                    continue;
                }
                LiveSpinePortraitHelper.TryCaptureMaterialFromSkeleton(skeleton);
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
                anchor.ChildScaleYRatio = GetChildScaleYRatio(target, skeleton.transform);
                anchor.SkinRoot = skinRoot;
                anchor.SkeletonTransform = skeleton.transform;
                anchor.PlacementName = placementName;
                anchor.Prefix = prefix;
                anchor.IsLocalPlayer = true;

                float mainMenuScaleY = GetMainMenuOrigScaleY(skinRoot, skelType, prefix);
                ApplyRuleToAnchor(anchor, mainMenuScaleY);
                SuppressNativeVfxUnder(placementNode);
            }
        }

        private static Type _particleRendererType;
        private static Type _particleSystemType;
        private static MethodInfo _particleStopMethod;
        private static Type _skeletonRendererType;
        private static Type _skeletonGraphicType;
        private static Type _skeletonPartsRendererType;
        private static Type _vfxTriggerType;
        private static Type _vfxEventHandlerType;
        private static Type _boneFollowerType;
        private static bool _vfxTypesResolved;

        private static void EnsureVfxTypes()
        {
            if (_vfxTypesResolved)
            {
                return;
            }
            _vfxTypesResolved = true;
            _particleRendererType = AccessTools.TypeByName("UnityEngine.ParticleSystemRenderer");
            _particleSystemType = AccessTools.TypeByName("UnityEngine.ParticleSystem");
            if (_particleSystemType != null)
            {
                _particleStopMethod = AccessTools.Method(
                    _particleSystemType, "Stop", new Type[] { typeof(bool) });
            }
            _skeletonRendererType = AccessTools.TypeByName("Spine.Unity.SkeletonRenderer");
            _skeletonGraphicType = AccessTools.TypeByName("Spine.Unity.SkeletonGraphic");
            _skeletonPartsRendererType = AccessTools.TypeByName("Spine.Unity.SkeletonPartsRenderer");
            _vfxTriggerType = AccessTools.TypeByName("SkeletonAnimationVfxTrigger");
            _vfxEventHandlerType = AccessTools.TypeByName("SpineAnimationVFXEventHandler");
            _boneFollowerType = AccessTools.TypeByName("Spine.Unity.BoneFollower");
        }

        private static bool IsPlacementRootName(string name)
        {
            if (string.IsNullOrEmpty(name))
            {
                return false;
            }
            return string.Equals(name, "MainMenu", StringComparison.Ordinal) ||
                string.Equals(name, "PvpScreen", StringComparison.Ordinal) ||
                string.Equals(name, "EndOfDayScreen", StringComparison.Ordinal) ||
                string.Equals(name, "EndOfGameScreen", StringComparison.Ordinal) ||
                string.Equals(name, "CollectionsScreen", StringComparison.Ordinal);
        }

        internal static Transform ResolvePlacementContainer(Transform node)
        {
            if (node == null)
            {
                return null;
            }
            Transform cur = node;
            for (int depth = 0; depth < 4 && cur != null; depth++)
            {
                if (IsPlacementRootName(cur.gameObject.name))
                {
                    return cur;
                }
                if (cur.gameObject.name != null &&
                    cur.gameObject.name.EndsWith("_SE_P", StringComparison.Ordinal))
                {
                    break;
                }
                cur = cur.parent;
            }
            return node;
        }

        private static void MarkProtectedSubtree(
            GameObject go,
            Transform stopAt,
            HashSet<GameObject> protectedObjects,
            HashSet<GameObject> protectedAncestors)
        {
            if (go == null)
            {
                return;
            }
            protectedObjects.Add(go);
            Transform cur = go.transform;
            while (cur != null)
            {
                protectedAncestors.Add(cur.gameObject);
                if (cur == stopAt)
                {
                    break;
                }
                cur = cur.parent;
            }
        }

        private static bool HasComponentNamed(GameObject go, string typeName)
        {
            if (go == null || string.IsNullOrEmpty(typeName))
            {
                return false;
            }
            Component[] comps = go.GetComponents<Component>();
            if (comps == null)
            {
                return false;
            }
            for (int i = 0; i < comps.Length; i++)
            {
                Component c = comps[i];
                if (c != null && string.Equals(c.GetType().Name, typeName, StringComparison.Ordinal))
                {
                    return true;
                }
            }
            return false;
        }

        internal static void SuppressNativeVfxUnder(Transform root)
        {
            if (root == null)
            {
                return;
            }
            EnsureVfxTypes();
            try
            {
                // 1. Protect the custom Spine skeleton's own renderer(s) and standing overlays.
                HashSet<GameObject> protectedObjects = new HashSet<GameObject>();
                HashSet<GameObject> protectedAncestors = new HashSet<GameObject>();
                Type[] protectedTypes = new Type[]
                {
                    SpineAnimationHelper.SkeletonAnimationType,
                    _skeletonRendererType,
                    _skeletonGraphicType,
                    _skeletonPartsRendererType
                };
                for (int i = 0; i < protectedTypes.Length; i++)
                {
                    Type pt = protectedTypes[i];
                    if (pt == null)
                    {
                        continue;
                    }
                    Component[] found = root.GetComponentsInChildren(pt, true);
                    if (found == null)
                    {
                        continue;
                    }
                    for (int j = 0; j < found.Length; j++)
                    {
                        if (found[j] != null)
                        {
                            MarkProtectedSubtree(
                                found[j].gameObject,
                                root,
                                protectedObjects,
                                protectedAncestors);
                        }
                    }
                }

                Renderer[] allRenderers = root.GetComponentsInChildren<Renderer>(true);
                if (allRenderers != null)
                {
                    for (int i = 0; i < allRenderers.Length; i++)
                    {
                        Renderer r = allRenderers[i];
                        if (r == null)
                        {
                            continue;
                        }
                        if (string.Equals(r.gameObject.name, "LivePortraitDisplay", StringComparison.Ordinal) ||
                            HasComponentNamed(r.gameObject, "WorldStandingOverlayMarker"))
                        {
                            MarkProtectedSubtree(
                                r.gameObject,
                                root,
                                protectedObjects,
                                protectedAncestors);
                        }
                    }
                }

                // 2. Stop all ParticleSystems & disable ParticleSystemRenderers.
                if (_particleRendererType != null)
                {
                    Component[] renderers = root.GetComponentsInChildren(_particleRendererType, true);
                    if (renderers != null)
                    {
                        for (int i = 0; i < renderers.Length; i++)
                        {
                            Renderer r = renderers[i] as Renderer;
                            if (r != null && !protectedObjects.Contains(r.gameObject))
                            {
                                if (r.enabled)
                                {
                                    r.enabled = false;
                                }
                                if (!protectedAncestors.Contains(r.gameObject) && r.gameObject.activeSelf)
                                {
                                    r.gameObject.SetActive(false);
                                }
                            }
                        }
                    }
                }
                if (_particleSystemType != null && _particleStopMethod != null)
                {
                    Component[] systems = root.GetComponentsInChildren(_particleSystemType, true);
                    if (systems != null)
                    {
                        for (int i = 0; i < systems.Length; i++)
                        {
                            Component ps = systems[i];
                            if (ps != null)
                            {
                                _particleStopMethod.Invoke(ps, new object[] { true });
                                if (!protectedAncestors.Contains(ps.gameObject) && ps.gameObject.activeSelf)
                                {
                                    ps.gameObject.SetActive(false);
                                }
                            }
                        }
                    }
                }

                // 3. Disable non-particle native VFX Renderers (MeshRenderer/SpriteRenderer/TrailRenderer/etc.)
                //    such as Founder skins' FX_SerpentSigils, FX_AetherCoils, FX_IonWake, FX_PrismSweep,
                //    FX_FrostChord, FX_Fireflies, BeastEyes, FX_Heartstone, FX_NeonVisor, etc.
                if (allRenderers != null)
                {
                    for (int i = 0; i < allRenderers.Length; i++)
                    {
                        Renderer r = allRenderers[i];
                        if (r == null || protectedObjects.Contains(r.gameObject))
                        {
                            continue;
                        }
                        if (r.enabled)
                        {
                            r.enabled = false;
                        }
                        if (!protectedAncestors.Contains(r.gameObject) && r.gameObject.activeSelf)
                        {
                            r.gameObject.SetActive(false);
                        }
                    }
                }

                // 4. Disable Spine VFX event triggers so animations cannot re-activate native VFX later.
                Type[] triggerTypes = new Type[] { _vfxTriggerType, _vfxEventHandlerType };
                for (int i = 0; i < triggerTypes.Length; i++)
                {
                    Type tt = triggerTypes[i];
                    if (tt == null)
                    {
                        continue;
                    }
                    Component[] triggers = root.GetComponentsInChildren(tt, true);
                    if (triggers == null)
                    {
                        continue;
                    }
                    for (int j = 0; j < triggers.Length; j++)
                    {
                        Behaviour beh = triggers[j] as Behaviour;
                        if (beh != null && beh.enabled)
                        {
                            beh.enabled = false;
                        }
                    }
                }

                // 5. Deactivate non-protected BoneFollower containers (Follow snake23 / Follow root / etc.).
                if (_boneFollowerType != null)
                {
                    Component[] followers = root.GetComponentsInChildren(_boneFollowerType, true);
                    if (followers != null)
                    {
                        for (int i = 0; i < followers.Length; i++)
                        {
                            Component bf = followers[i];
                            if (bf != null &&
                                !protectedObjects.Contains(bf.gameObject) &&
                                !protectedAncestors.Contains(bf.gameObject) &&
                                bf.gameObject.activeSelf)
                            {
                                bf.gameObject.SetActive(false);
                            }
                        }
                    }
                }
            }
            catch
            {
            }
        }

        internal static bool HasManagedCustomSkeleton(GameObject container)
        {
            if (container == null)
            {
                return false;
            }
            Type skelType = SpineAnimationHelper.SkeletonAnimationType;
            if (skelType == null)
            {
                return false;
            }
            Component[] skeletons = container.GetComponentsInChildren(skelType, true);
            if (skeletons == null || skeletons.Length == 0)
            {
                return false;
            }
            foreach (Component skeleton in skeletons)
            {
                if (skeleton == null)
                {
                    continue;
                }
                LiveSpinePortraitHelper.TryCaptureMaterialFromSkeleton(skeleton);
                UnityEngine.Object dataAsset = SpineAnimationHelper.GetSkeletonDataAsset(skeleton);
                if (dataAsset == null || string.IsNullOrEmpty(dataAsset.name))
                {
                    continue;
                }
                if (dataAsset.name.StartsWith("OrigRuntime_", StringComparison.Ordinal))
                {
                    continue;
                }
                string prefix = TriggerConfig.NormalizePrefix(dataAsset.name);
                if (!string.IsNullOrEmpty(prefix) && TriggerConfig.IsManagedPrefix(prefix))
                {
                    return true;
                }
            }
            return false;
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
                float childRatio = anchor.ChildScaleYRatio > 0.0001f ? anchor.ChildScaleYRatio : 1f;
                float sceneScaleY = Math.Abs(anchor.OrigLocalScale.y) * childRatio;
                if (sceneScaleY > 0.01f)
                {
                    float ratio = mainMenuScaleY / sceneScaleY;
                    if (Math.Abs(ratio - 1f) > 0.01f)
                    {
                        baseMult = Mathf.Clamp(ratio, 0.20f, 2.50f);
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
            // Eliminate first-frame mirror flicker when intermediate child transforms
            // between anchor and SkeletonTransform carry negative localScale.x.
            if (anchor.SkeletonTransform != null && anchor.SkeletonTransform.lossyScale.x < 0f)
            {
                newScale.x = -newScale.x;
                anchor.transform.localScale = newScale;
            }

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
                float mainMenuScaleY = GetMainMenuOrigScaleY(anchor.SkinRoot, skelType, anchor.Prefix);
                ApplyRuleToAnchor(anchor, mainMenuScaleY);
                Transform plcNode =
                    (anchor.SkinRoot != null && !string.IsNullOrEmpty(anchor.PlacementName))
                        ? anchor.SkinRoot.transform.Find(anchor.PlacementName)
                        : null;
                SuppressNativeVfxUnder(plcNode != null ? plcNode : anchor.transform);
            }
        }
    }

    [HarmonyPatch]
    internal static class SkinEditSetVfxSuppressPatch
    {
        private static MethodBase TargetMethod()
        {
            Type skinEditType = AccessTools.TypeByName("SkinEdit.SkinEditComponent");
            if (skinEditType == null)
            {
                return null;
            }
            foreach (MethodInfo m in skinEditType.GetMethods(
                BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance))
            {
                if (string.Equals(m.Name, "SetVFX", StringComparison.Ordinal))
                {
                    ParameterInfo[] ps = m.GetParameters();
                    if (ps.Length >= 2 && ps[0].ParameterType == typeof(GameObject) && ps[1].ParameterType == typeof(bool))
                    {
                        return m;
                    }
                }
            }
            return null;
        }

        private static bool Prepare()
        {
            return TargetMethod() != null;
        }

        private static void Prefix(GameObject __0, ref bool __1)
        {
            if (!__1 || __0 == null || !TriggerConfig.HasAnyFeatureEnabled())
            {
                return;
            }
            try
            {
                if (ScenePlacementHelper.HasManagedCustomSkeleton(__0))
                {
                    __1 = false;
                    ScenePlacementHelper.SuppressNativeVfxUnder(
                        ScenePlacementHelper.ResolvePlacementContainer(__0.transform));
                }
            }
            catch
            {
            }
        }
    }

    [HarmonyPatch]
    internal static class SkinEditSetPlacementVfxPatch
    {
        private static MethodBase TargetMethod()
        {
            Type skinEditType = AccessTools.TypeByName("SkinEdit.SkinEditComponent");
            if (skinEditType == null)
            {
                return null;
            }
            return AccessTools.Method(skinEditType, "SetPlacement");
        }

        private static bool Prepare()
        {
            return TargetMethod() != null;
        }

        private static void Postfix(Component __instance, object[] __args)
        {
            if (__instance == null || !TriggerConfig.HasAnyFeatureEnabled())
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
            try
            {
                // Synchronously apply scene placement & suppress native VFX (including
                // MeshRenderer VFX on Founder skins) the instant SetPlacement activates
                // EndOfDayScreen / EndOfGameScreen / MainMenu / CollectionsScreen,
                // eliminating even a 1-frame VFX flash on settlement screens.
                ScenePlacementHelper.ApplyToScreenRoot(__instance.gameObject, placementName, true);
            }
            catch
            {
            }
        }
    }
}
