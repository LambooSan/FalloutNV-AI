#pragma once

#include <nlohmann/json.hpp>

#include <string>
#include <vector>

class TESObjectREFR;
class TESFaction;
class TESReputation;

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

	// Includes "condition": what ails the player (see PlayerCondition).
	json DescribePlayer();

	// How the player is doing, for companions to notice: "crippled" limbs, "rads", hardcore needs
	// ("thirst", "hunger", "sleep": 0..1000, all 0 outside hardcore) and "effects": what they are
	// under, [{name, kind}] where kind is "addiction" or "effect" (a chem, drink or food wearing off).
	json PlayerCondition();

	// Food, drink and medicine `ref` carries: [{key, name, count}], most first.
	json AidCarried(TESObjectREFR* ref, UInt32 maxCount);

	// Returns null when the reference is not an actor.
	json DescribeActor(TESObjectREFR* ref);

	// Quest progress for lore conditions. The companion names the quests it
	// cares about ({"mod", "id"} keys); every request then carries their state,
	// along with every quest in the player's objective list and its objectives.
	// The three evaluators are the game's own condition functions
	// (GetStageDone, GetQuestCompleted, GetQuestRunning) from xNVSE's command table.
	using ConditionEval = bool (*)(TESObjectREFR*, void*, void*, double*);
	void SetQuestConditions(ConditionEval stageDone, ConditionEval completed, ConditionEval running,
		ConditionEval stage = nullptr);
	void WatchQuests(const json& keys);
	json QuestStates();

	// Living actors near the player (the game's high-process list), closest first,
	// each with "distance" (game units, ~1.43 cm each), "sees_player" and "in_combat".
	// Uses the game's GetDead / GetLOS / IsInCombat / ... condition functions.
	void SetActorConditions(ConditionEval dead, ConditionEval lineOfSight, ConditionEval inCombat,
		ConditionEval itemCount, ConditionEval sitting, ConditionEval actorValue, ConditionEval playerTeammate);
	// Whether talking gestures would look right: a standing, unarmed human not in combat.
	bool CanGesture(TESObjectREFR* ref);
	// Living actors within maxDistance who are in combat (with the player or anyone).
	std::vector<TESObjectREFR*> ActorsInCombat(float maxDistance, TESObjectREFR* center = nullptr);
	// Every living actor within maxDistance of the player, in no particular order.
	std::vector<TESObjectREFR*> ActorsAround(float maxDistance, TESObjectREFR* center = nullptr);
	bool InCombat(TESObjectREFR* ref);
	bool IsPlayerTeammate(TESObjectREFR* ref);
	// Reputation and the per-faction crime flags (GetReputation, GetReputationThreshold,
	// GetPCFactionAttack, GetPCFactionMurder, GetPCEnemyofFaction). Each faction in DescribeActor
	// then carries "reputation" (fame/infamy) and "grudge" (attacked/murdered/enemy).
	void SetFactionConditions(ConditionEval reputation, ConditionEval reputationThreshold, ConditionEval factionAttack,
		ConditionEval factionMurder, ConditionEval enemyOfFaction);
	// GetCurrentAIProcedure, GetHealthPercentage and GetSleeping: DescribeActor's "ai_procedure", "health"
	// and "sleeping".
	// Who the plugin keeps on a follow / stay / sleep package ("follow", "stay", "sleep"; null: nobody):
	// reported with every actor as "escort", the game's own word on it (see ARCHITECTURE.md).
	using EscortLookup = const char* (*)(UInt32 refId);
	void SetEscortLookup(EscortLookup lookup);
	// What the camp adds to each actor DescribeActor reports (main.cpp: for the player, the nearest
	// campfire and the recipes they know; for anyone, the bedrolls they carry).
	using ActorExtras = void (*)(TESObjectREFR* ref, json& actor);
	void SetActorExtras(ActorExtras extras);
	// GetSleeping on an actor: 0 awake, 1 about to sleep, 2 getting into bed, 3 asleep, 4 getting up; -1 unknown.
	int SleepState(TESObjectREFR* ref);
	void SetStateConditions(ConditionEval currentAIProcedure, ConditionEval healthPercentage,
		ConditionEval sleeping);
	std::vector<TESFaction*> FactionsOf(TESObjectREFR* ref);
	// The player attacked / killed one of the faction: its members turn on them on sight.
	bool PlayerAttacked(TESFaction* faction);
	bool PlayerMurdered(TESFaction* faction);
	// The reputation (Goodsprings, NCR, ...) of the first faction of the NPC that has one, or null.
	TESReputation* ReputationOf(TESObjectREFR* ref);
	// Current value of an actor value (eActorVal_* code), e.g. Assistance.
	int ActorValue(TESObjectREFR* ref, UInt32 code);
	json NearbyActors(float maxDistance, UInt32 maxCount);
	// Dead actors near the player, closest first: ref_id, name, kind ("npc"/"creature"), distance.
	json NearbyBodies(float maxDistance, UInt32 maxCount);
	// Places an NPC could lead the player to, closest first: doors (named after where they lead: "Atomic
	// Wrangler") and map markers in the player's cell and the cells around it. ref_id, name, kind
	// ("door"/"marker"), distance. One entry per name: the nearest.
	json NearbyPlaces(float maxDistance, UInt32 maxCount);
	// The nearest reference to the player made from `baseId` (not deleted or disabled), within maxDistance.
	TESObjectREFR* NearestOfBase(UInt32 baseId, float maxDistance);
	// A place from NearbyPlaces by its ref ID (it may be in a cell not loaded), or null.
	TESObjectREFR* PlaceRef(UInt32 refId);

	// A living NPC or creature reference by its ref ID, or null.
	TESObjectREFR* LivingActor(UInt32 refId);
	// The form a {"mod", "id"} key names in the current load order, or null.
	TESForm* FormByKey(const json& key);
	// Whether a form is something that can sit in an inventory (weapon, aid, ammo, misc, armor, book, key).
	bool IsInventoryItem(const TESForm* form);
	// How many of a form (e.g. caps, 0x0000000F) the reference carries.
	int ItemCount(TESObjectREFR* ref, UInt32 formId);
	// What the player carries that they could hand over: food and drink first, then misc, ammo,
	// weapons, armor, books. No caps, keys or quest items. [{key, name, count, kind}, ...]
	json PlayerInventory(UInt32 maxCount);

	// A form's name as the player sees it, in UTF-8.
	std::string DisplayName(TESForm* form);

	// {"mod", "id"} as the companion names forms.
	json KeyOf(TESForm* form);

	// How many of `item` `ref` has on (worn armour, the weapon in hand).
	int WornCount(TESObjectREFR* ref, TESForm* item);

	// Every item `ref` carries (as listed in its inventory changes) with how many.
	std::vector<std::pair<TESForm*, int>> CarriedCounts(TESObjectREFR* ref);
}
