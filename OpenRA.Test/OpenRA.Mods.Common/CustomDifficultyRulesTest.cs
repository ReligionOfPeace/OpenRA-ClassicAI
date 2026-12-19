#region Copyright & License Information
/*
 * Copyright (c) The OpenRA Developers and Contributors
 * This file is part of OpenRA, which is free software. It is made
 * available to you under the terms of the GNU General Public License
 * as published by the Free Software Foundation, either version 3 of
 * the License, or (at your option) any later version. For more
 * information, see COPYING.
 */
#endregion

// Agentic Gemini 4 Hydrogen High
using System.Collections.Generic;
using System.IO;
using System.Linq;
using NUnit.Framework;
using OpenRA.Mods.Common.Traits;
using OpenRA.Support;

namespace OpenRA.Test
{
	[TestFixture]
	sealed class CustomDifficultyRulesTest
	{
		[Test]
		public void DefaultModifiersReturnNeutralValues()
		{
			var mods = CustomDifficultyModifiers.Default;
			Assert.That(mods.Firepower, Is.EqualTo(100));
			Assert.That(mods.Armor, Is.EqualTo(100));
			Assert.That(mods.Groundspeed, Is.EqualTo(100));
			Assert.That(mods.Airspeed, Is.EqualTo(100));
			Assert.That(mods.ROF, Is.EqualTo(100));
			Assert.That(mods.Cost, Is.EqualTo(100));
			Assert.That(mods.BuildTime, Is.EqualTo(100));
			Assert.That(mods.BotTickInterval, Is.EqualTo(1));
			Assert.That(mods.BotOrderQuotient, Is.EqualTo(0));
			Assert.That(mods.GetByKey("UnknownKey"), Is.EqualTo(100));
		}

		[Test]
		public void ParsesPresetWithHumanBotAndBotTypesOverrides()
		{
			var yaml = MiniYaml.FromString(@"
Label: Custom AI Test
BotCondition: ai-test-cond
Human:
	Firepower: 115
	ActorCondition: human-buff
Bot:
	BotTickInterval: 2
	BotOrderQuotient: 8
	Cost: 90
BotTypes:
	rush:
		BotTickInterval: 1
		BotOrderQuotient: 1
		Groundspeed: 120
Players:
	USSR:
		Armor: 130
", "test.yaml");

			var preset = new CustomDifficultyPreset(new MiniYaml(null, yaml));
			Assert.That(preset.Label, Is.EqualTo("Custom AI Test"));
			Assert.That(preset.BotCondition, Is.EqualTo("ai-test-cond"));
			Assert.That(preset.Human.Firepower, Is.EqualTo(115));
			Assert.That(preset.Human.ActorCondition, Is.EqualTo("human-buff"));
			Assert.That(preset.Bot.BotTickInterval, Is.EqualTo(2));
			Assert.That(preset.Bot.BotOrderQuotient, Is.EqualTo(8));
			Assert.That(preset.Bot.Cost, Is.EqualTo(90));
			Assert.That(preset.BotTypes["rush"].BotTickInterval, Is.EqualTo(1));
			Assert.That(preset.BotTypes["rush"].Groundspeed, Is.EqualTo(120));
			Assert.That(preset.Players["USSR"].Armor, Is.EqualTo(130));
		}

		[Test]
		public void LoadsPresetsIntoCustomDifficultyRulesInfo()
		{
			var yaml = MiniYaml.FromString(@"
DefaultPreset: off
Presets:
	off:
		Label: Off
	brutal:
		Label: Brutal
		Bot:
			Firepower: 125
			BotTickInterval: 1
", "rules.yaml");

			var info = FieldLoader.Load<CustomDifficultyRulesInfo>(new MiniYaml(null, yaml));
			Assert.That(info.DefaultPreset, Is.EqualTo("off"));
			Assert.That(info.Presets.ContainsKey("off"), Is.True);
			Assert.That(info.Presets.ContainsKey("brutal"), Is.True);
			Assert.That(info.Presets["brutal"].Bot.Firepower, Is.EqualTo(125));
		}

		[Test]
		public void EnumeratesConditionsFromAllPresetOverrides()
		{
			var yaml = MiniYaml.FromString(@"
Presets:
	classic:
		PlayerCondition: all-players
		HumanCondition: human-player
		BotCondition: bot-player
		Human:
			Condition: human-modifier
		Bot:
			Condition: bot-modifier
		BotTypes:
			turtle:
				Condition: turtle-modifier
		Players:
			Player1:
				Condition: named-player, second-condition
", "rules.yaml");
			var info = FieldLoader.Load<CustomDifficultyRulesInfo>(new MiniYaml(null, yaml));
			Assert.That(info.Presets["classic"].PossibleConditions(), Is.EquivalentTo([
				"all-players", "human-player", "bot-player", "human-modifier", "bot-modifier",
				"turtle-modifier", "named-player", "second-condition",
			]));
		}

		[TestCase("ra", "rush")]
		[TestCase("ra", "normal")]
		[TestCase("ra", "turtle")]
		[TestCase("ra", "naval")]
		[TestCase("cnc", "cabal")]
		[TestCase("cnc", "watson")]
		[TestCase("cnc", "hal9001")]
		[TestCase("d2k", "omnius")]
		[TestCase("d2k", "vidious")]
		[TestCase("d2k", "gladius")]
		public void ClassicBotHasOneMcvManagerAtEachDifficulty(string mod, string bot)
		{
			var rules = Path.Combine(TestContext.CurrentContext.TestDirectory, "ClassicBotRules", mod);
			var merged = MiniYaml.Merge([
				MiniYaml.FromFile(Path.Combine(rules, "ai.yaml")),
				MiniYaml.FromFile(Path.Combine(rules, "classic-ai.yaml")),
			]);
			var difficulty = merged.Single(n => n.Key == "World").Value.NodeWithKey("CustomDifficultyRules");
			var presets = FieldLoader.Load<CustomDifficultyRulesInfo>(difficulty.Value).Presets;
			var traits = merged.Single(n => n.Key == "Player").Value.Nodes;
			var managers = traits.Where(n => n.Key.Split('@')[0] is "McvManagerBotModule" or "McvExpansionManagerBotModule")
				.Select(n => n.Value.NodeWithKeyOrDefault("RequiresCondition")?.Value.Value)
				.Select(condition => condition == null ? null : new BooleanExpression(condition)).ToArray();
			foreach (var preset in presets)
			{
				var conditions = new Dictionary<string, int> { [$"enable-{bot}-ai"] = 1 };
				foreach (var condition in CustomDifficultyPreset.SplitConditions(preset.Value.BotCondition))
					conditions[condition] = 1;

				Assert.That(managers.Count(condition => condition == null || condition.Evaluate(conditions)),
					Is.EqualTo(1), $"{mod}, {bot}, {preset.Key}");
			}
		}

		[Test]
		public void SplitsCommaSeparatedConditions()
		{
			var parsed = CustomDifficultyPreset.SplitConditions(" classic-ai-override, , classic-hard-ai ").ToArray();
			Assert.That(parsed, Is.EqualTo(new[] { "classic-ai-override", "classic-hard-ai" }));
			Assert.That(CustomDifficultyPreset.SplitConditions(null).ToArray(), Is.Empty);
			Assert.That(CustomDifficultyPreset.SplitConditions("   ").ToArray(), Is.Empty);
		}
	}
}
