#pragma once

#include <nlohmann/json.hpp>

#include <string>
#include <vector>

class TESObjectREFR;

// Reading game state into JSON for the companion.
// Everything here touches game memory, so call it from the game thread only.
namespace fnvai
{
	using json = nlohmann::json;

	// The game stores text in a legacy ANSI code page (1251 for Russian, 1252
	// for English). The companion speaks UTF-8, so text is converted at the edge.
	void SetGameCodePage(unsigned int codePage);
	std::string ToUtf8(const char* gameText);
	std::string FromUtf8(const std::string& utf8);

	// Strings the companion uses to work out the game's language.
	json LanguageProbe();

	json DescribePlayer();

	// Returns null when the reference is not an actor.
	json DescribeActor(TESObjectREFR* ref);

	// Quest progress for lore conditions. The companion names the quests it
	// cares about ({"mod", "id"} keys); every request then carries their state.
	// The three evaluators are the game's own condition functions
	// (GetStageDone, GetQuestCompleted, GetQuestRunning) from xNVSE's command table.
	using ConditionEval = bool (*)(TESObjectREFR*, void*, void*, double*);
	void SetQuestConditions(ConditionEval stageDone, ConditionEval completed, ConditionEval running);
	void WatchQuests(const json& keys);
	json QuestStates();

	// Living actors near the player (the game's high-process list), closest first,
	// each with "distance" (game units, ~1.43 cm each), "sees_player" and "in_combat".
	// Uses the game's GetDead / GetLOS / IsInCombat condition functions.
	void SetActorConditions(ConditionEval dead, ConditionEval lineOfSight, ConditionEval inCombat,
		ConditionEval itemCount, ConditionEval sitting);
	// Whether talking gestures would look right: a standing, unarmed human not in combat.
	bool CanGesture(TESObjectREFR* ref);
	// Living actors within maxDistance who are in combat (with the player or anyone).
	std::vector<TESObjectREFR*> ActorsInCombat(float maxDistance);
	json NearbyActors(float maxDistance, UInt32 maxCount);

	// A living NPC or creature reference by its ref ID, or null.
	TESObjectREFR* LivingActor(UInt32 refId);
	// The form a {"mod", "id"} key names in the current load order, or null.
	TESForm* FormByKey(const json& key);
	// Whether a form is something that can sit in an inventory (weapon, aid, ammo, misc, armor, book, key).
	bool IsInventoryItem(const TESForm* form);
	// How many of a form (e.g. caps, 0x0000000F) the reference carries.
	int ItemCount(TESObjectREFR* ref, UInt32 formId);
}
