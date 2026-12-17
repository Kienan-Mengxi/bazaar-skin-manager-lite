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

            float loadDeadline = Time.unscaledTime + 5.0f;
            while (Time.unscaledTime < loadDeadline)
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
