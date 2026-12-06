#include "GameContext.h"

#include "Coop.h"

#include "GameAPI.h"
#include "GameData.h"
#include "GameExtraData.h"
#include "GameForms.h"
#include "GameObjects.h"
#include "GameEffects.h"  // after GameObjects.h: it needs MagicCaster / MagicTarget

#include <algorithm>
#include <unordered_map>
#include <vector>

namespace fnvai
{
	namespace
	{
		unsigned int g_codePage = 1251;

		ConditionEval g_getStage = nullptr;
		ConditionEval g_getStageDone = nullptr;
		ConditionEval g_getQuestCompleted = nullptr;
		ConditionEval g_getQuestRunning = nullptr;
		std::vector<TESQuest*> g_watchedQuests;

		ConditionEval g_getDead = nullptr;
		ConditionEval g_getLineOfSight = nullptr;
		ConditionEval g_isInCombat = nullptr;
		ConditionEval g_getItemCount = nullptr;
		ConditionEval g_getSitting = nullptr;
		ConditionEval g_getActorValue = nullptr;
		ConditionEval g_getPlayerTeammate = nullptr;

		ConditionEval g_getReputation = nullptr;
		ConditionEval g_getReputationThreshold = nullptr;
		ConditionEval g_getPCFactionAttack = nullptr;
		ConditionEval g_getPCFactionMurder = nullptr;
		ConditionEval g_getPCEnemyofFaction = nullptr;
		ConditionEval g_getCurrentAIProcedure = nullptr;
		ConditionEval g_getHealthPercentage = nullptr;
		ConditionEval g_getSleeping = nullptr;
		EscortLookup g_escortOf = nullptr;
		ActorExtras g_actorExtras = nullptr;
		constexpr int kSleepStateAsleep = 3;  // GetSleeping: 0 awake .. 3 asleep, 4 wants to wake up
		// GetReputation / AddReputation index, as the game's own scripts use it.
		constexpr UInt32 kInfamy = 0;
		constexpr UInt32 kFame = 1;

		// The game's process lists at 0x11E0E80, laid out as JIP LN reads them (xNVSE's own
		// ActorProcessManager is marked unverified). Actors near the player are in the
		// "high" bucket: objects[beginOffsets[0] .. endOffsets[0]).
		struct ProcessLists
		{
			UInt32 unk000;
			NiTArray<TESObjectREFR*> objects;  // 04
			UInt32 beginOffsets[4];            // 14  high, mid-high, mid-low, low
			UInt32 endOffsets[4];              // 24
		};
		ProcessLists* const g_processLists = reinterpret_cast<ProcessLists*>(0x011E0E80);

		// Runs a condition function on `subject` (the "thisObj" of e.g. Ref.GetDead).
		bool EvaluateOn(ConditionEval condition, TESObjectREFR* subject, void* arg1 = nullptr, void* arg2 = nullptr)
		{
			double result = 0;
			return condition && condition(subject, arg1, arg2, &result) && result != 0;
		}

		// The number a condition function returns (e.g. GetReputation Rep 1), or 0 if it isn't available.
		double ValueOf(ConditionEval condition, void* arg1, void* arg2 = nullptr)
		{
			double result = 0;
			return condition && condition(PlayerCharacter::GetSingleton(), arg1, arg2, &result) ? result : 0;
		}

		// A condition function's value on `subject` (e.g. Ref.GetHealthPercentage), or `fallback`.
		double StateOf(ConditionEval condition, TESObjectREFR* subject, double fallback)
		{
			double result = 0;
			return condition && condition(subject, nullptr, nullptr, &result) ? result : fallback;
		}

		// Runs a condition function that takes its form as a parameter (e.g. GetStageDone Quest Stage).
		bool Evaluate(ConditionEval condition, void* arg1, void* arg2 = nullptr)
		{
			return EvaluateOn(condition, nullptr, arg1, arg2);
		}

		// Form ID of the "Bottle Cap" item in FalloutNV.esm. Every localization
		// renames it, which makes it a reliable language fingerprint.
		constexpr UInt32 kCapsFormId = 0x0000000F;

		std::string Convert(const char* text, unsigned int fromCodePage, unsigned int toCodePage)
		{
			if (!text || !*text)
				return {};
			const int wideLength = MultiByteToWideChar(fromCodePage, 0, text, -1, nullptr, 0);
			if (wideLength <= 0)
				return {};
			std::wstring wide(wideLength, L'\0');
			MultiByteToWideChar(fromCodePage, 0, text, -1, wide.data(), wideLength);

			const int length = WideCharToMultiByte(toCodePage, 0, wide.c_str(), -1, nullptr, 0, nullptr, nullptr);
			if (length <= 0)
				return {};
			std::string result(length, '\0');
			WideCharToMultiByte(toCodePage, 0, wide.c_str(), -1, result.data(), length, nullptr, nullptr);
			result.pop_back();  // drop the terminator the API counted
			return result;
		}

		// Like xNVSE's GetFullName, but returns an empty string instead of "<no name>".
		std::string NameOf(TESForm* form)
		{
			if (!form)
				return {};
			TESFullName* fullName = form->GetFullName();
			if (!fullName || !fullName->name.m_data || !fullName->name.m_dataLen)
				return {};
			return ToUtf8(fullName->name.m_data);
		}

		// Identifies a form independently of load order: the file that defines it
		// plus its ID within that file. The companion looks these up in the ESMs
		// to find editor IDs (e.g. "GSSunnySmiles"), which no localization changes.
		json FormKey(TESForm* form)
		{
			if (!form)
				return nullptr;
			const UInt32 modIndex = form->refID >> 24;
			if (modIndex == 0xFF)
				return nullptr;  // created at runtime, not in any file
			const char* mod = DataHandler::Get()->GetNthModName(modIndex);
			return {{"mod", mod ? mod : ""}, {"id", form->refID & 0x00FFFFFF}};
		}

		json DescribeLocation(TESObjectREFR* ref)
		{
			TESObjectCELL* cell = ref->parentCell;
			if (!cell)
				return nullptr;
			auto* worldspace = reinterpret_cast<TESForm*>(cell->worldSpace);
			return {
				{"cell", NameOf(cell)},
				{"cell_key", FormKey(cell)},
				{"interior", cell->IsInterior()},
				{"worldspace", worldspace ? NameOf(worldspace) : std::string()},
				{"worldspace_key", FormKey(worldspace)},
			};
		}

		json DescribeFactions(TESNPC* npc)
		{
			json factions = json::array();
			for (auto it = npc->baseData.factionList.Begin(); !it.End(); ++it)
			{
				const auto* entry = it.Get();
				if (!entry || !entry->faction)
					continue;
				json faction = {
					{"name", NameOf(entry->faction)},
					{"key", FormKey(entry->faction)},
					{"rank", entry->rank},
				};
				// What the player did to this faction that its members hold against them.
				json grudge = json::array();
				if (PlayerAttacked(entry->faction))
					grudge.push_back("attacked");
				if (PlayerMurdered(entry->faction))
					grudge.push_back("murdered");
				if (EvaluateOn(g_getPCEnemyofFaction, PlayerCharacter::GetSingleton(), entry->faction))
					grudge.push_back("enemy");
				if (!grudge.empty())
					faction["grudge"] = std::move(grudge);
				if (TESReputation* reputation = entry->faction->reputation)
				{
					faction["reputation"] = {
						{"key", FormKey(reputation)},
						{"name", NameOf(reputation)},
						{"fame", ValueOf(g_getReputation, reputation, reinterpret_cast<void*>(kFame))},
						{"infamy", ValueOf(g_getReputation, reputation, reinterpret_cast<void*>(kInfamy))},
						// 0..3 each: together they give the reputation's name (Accepted, Shunned, ...)
						{"fame_level", ValueOf(g_getReputationThreshold, reputation, reinterpret_cast<void*>(kFame))},
						{"infamy_level", ValueOf(g_getReputationThreshold, reputation, reinterpret_cast<void*>(kInfamy))},
					};
				}
				factions.push_back(std::move(faction));
			}
			return factions;
		}
	}

	void SetGameCodePage(unsigned int codePage)
	{
		g_codePage = codePage;
	}

	std::string ToUtf8(const char* gameText)
	{
		return Convert(gameText, g_codePage, CP_UTF8);
	}

	std::string FromUtf8(const std::string& utf8)
	{
		return Convert(utf8.c_str(), CP_UTF8, g_codePage);
	}

	json LanguageProbe()
	{
		return {
			{"caps_name", NameOf(LookupFormByID(kCapsFormId))},
			{"code_page", g_codePage},
		};
	}

	json DescribePlayer()
	{
		PlayerCharacter* player = PlayerCharacter::GetSingleton();
		if (!player)
			return nullptr;
		json result = DescribeActor(player);
		result["is_player"] = true;
		result["condition"] = PlayerCondition();
		// In-game hours since the start (GameDaysPassed, FalloutNV.esm 0x39): rumours spread on this clock.
		if (TESForm* days = LookupFormByID(0x00000039); days && days->typeID == kFormType_TESGlobal)
			result["game_hours"] = static_cast<TESGlobal*>(days)->data * 24.0;
		// The time of day (GameHour, 0x38: 0..24), for NPCs not to talk of the setting sun at midnight.
		if (TESForm* hour = LookupFormByID(0x00000038); hour && hour->typeID == kFormType_TESGlobal)
			result["clock"] = static_cast<TESGlobal*>(hour)->data;
		return result;
	}

	namespace
	{
		// An actor value read through the game's GetActorValue condition; false if it couldn't be read
		// (a 0 from a failed call must not read as a crippled limb).
		bool ReadActorValue(TESObjectREFR* ref, UInt32 code, double& value)
		{
			value = 0;
			return ref && g_getActorValue && g_getActorValue(ref, reinterpret_cast<void*>(code), nullptr, &value);
		}
	}

	json PlayerCondition()
	{
		PlayerCharacter* player = PlayerCharacter::GetSingleton();
		if (!player)
			return nullptr;
		struct Limb { UInt32 code; const char* name; };
		constexpr Limb kLimbs[] = {{eActorVal_Head, "head"}, {eActorVal_Torso, "torso"},
			{eActorVal_LeftArm, "left_arm"}, {eActorVal_RightArm, "right_arm"},
			{eActorVal_LeftLeg, "left_leg"}, {eActorVal_RightLeg, "right_leg"}};
		json crippled = json::array();
		for (const Limb& limb : kLimbs)
		{
			double value;
			if (ReadActorValue(player, limb.code, value) && value <= 0)
				crippled.push_back(limb.name);
		}
		json result = {{"crippled", std::move(crippled)}};
		struct Need { UInt32 code; const char* name; };
		constexpr Need kNeeds[] = {{eActorVal_RadLevel, "rads"}, {eActorVal_Dehydration, "thirst"},
			{eActorVal_Hunger, "hunger"}, {eActorVal_Sleepdeprevation, "sleep"}};
		for (const Need& need : kNeeds)
		{
			double value;
			if (ReadActorValue(player, need.code, value))
				result[need.name] = static_cast<int>(value);
		}

		// Active effects: an addiction (a spell of type 10) for as long as it lasts; anything else only
		// while it wears off (a duration: chems, drink, food), not the constant ones from perks, traits
		// and worn gear.
		json effects = json::array();
		std::vector<std::string> seen;
		if (EffectNode* list = player->magicTarget.GetEffectList())
		{
			for (auto it = list->Begin(); !it.End(); ++it)
			{
				ActiveEffect* effect = it.Get();
				if (!effect || effect->bTerminated || !effect->magicItem)
					continue;
				const bool addiction = effect->spellType == SpellItem::kType_Addiction;
				if (!addiction && !(effect->duration > 0 && effect->timeElapsed < effect->duration))
					continue;
				const std::string name = ToUtf8(effect->magicItem->name.m_data);
				if (name.empty() || std::find(seen.begin(), seen.end(), name) != seen.end())
					continue;
				seen.push_back(name);
				effects.push_back({{"name", name}, {"kind", addiction ? "addiction" : "effect"}});
				if (effects.size() >= 8)
					break;
			}
		}
		result["effects"] = std::move(effects);
		return result;
	}

	json AidCarried(TESObjectREFR* ref, UInt32 maxCount)
	{
		std::vector<std::pair<int, json>> found;
		for (const auto& [item, count] : CarriedCounts(ref))
		{
			if (!item || item->typeID != kFormType_AlchemyItem || count <= 0 || item->IsQuestItem())
				continue;
			const std::string name = NameOf(item);
			if (!name.empty())
				found.emplace_back(count, json{{"key", FormKey(item)}, {"name", name}, {"count", count}});
		}
		std::stable_sort(found.begin(), found.end(), [](const auto& a, const auto& b) { return a.first > b.first; });
		json items = json::array();
		for (auto& [count, item] : found)
		{
			if (items.size() >= maxCount)
				break;
			items.push_back(std::move(item));
		}
		return items;
	}

	json PlayerInventory(UInt32 maxCount)
	{
		PlayerCharacter* player = PlayerCharacter::GetSingleton();
		ExtraContainerChanges* changes = player ? ExtraContainerChanges::GetForRef(player) : nullptr;
		if (!changes || !changes->data || !changes->data->objList)
			return json::array();
		struct Kind { UInt8 type; const char* name; };
		// In this order when the list is cut short: gear is what gets handed over most, and a pile of
		// junk must not push the armour off the end.
		constexpr Kind kKinds[] = {{kFormType_TESObjectWEAP, "weapon"}, {kFormType_TESObjectARMO, "armor"},
			{kFormType_AlchemyItem, "aid"}, {kFormType_TESAmmo, "ammo"}, {kFormType_TESObjectBOOK, "book"},
			{kFormType_TESObjectMISC, "misc"}};
		std::vector<std::pair<size_t, json>> found;
		std::vector<UInt32> seen;
		for (auto it = changes->data->objList->Begin(); !it.End(); ++it)
		{
			TESForm* item = it.Get() ? it.Get()->type : nullptr;
			if (!item || item->refID == 0x0000000F || item->IsQuestItem()
				|| std::find(seen.begin(), seen.end(), item->refID) != seen.end())
				continue;
			const auto kind = std::find_if(std::begin(kKinds), std::end(kKinds),
				[item](const Kind& k) { return k.type == item->typeID; });
			if (kind == std::end(kKinds))
				continue;  // keys and anything else that isn't something to hand over
			seen.push_back(item->refID);
			const int count = ItemCount(player, item->refID);
			const std::string name = NameOf(item);
			if (count <= 0 || name.empty())
				continue;
			// Worn copies are not the player's to give away by a word: only what's spare in the pack.
			const int worn = WornCount(player, item);
			json entry{{"key", FormKey(item)}, {"name", name}, {"count", count}, {"kind", kind->name}};
			if (worn)
				entry["worn"] = worn;
			found.emplace_back(kind - std::begin(kKinds), std::move(entry));
		}
		std::stable_sort(found.begin(), found.end(), [](const auto& a, const auto& b) { return a.first < b.first; });
		json items = json::array();
		for (auto& [rank, item] : found)
		{
			if (items.size() >= maxCount)
				break;
			items.push_back(std::move(item));
		}
		return items;
	}

	std::string DisplayName(TESForm* form)
	{
		return NameOf(form);
	}

	json KeyOf(TESForm* form)
	{
		return FormKey(form);
	}

	int WornCount(TESObjectREFR* ref, TESForm* item)
	{
		ExtraContainerChanges* changes = ref ? ExtraContainerChanges::GetForRef(ref) : nullptr;
		if (!changes || !changes->data || !changes->data->objList || !item)
			return 0;
		ExtraContainerChanges::EntryData* entry = changes->data->objList->FindForItem(item);
		if (!entry || !entry->extendData)
			return 0;
		int worn = 0;
		for (auto it = entry->extendData->Begin(); !it.End(); ++it)
		{
			ExtraDataList* extra = it.Get();
			if (extra && (extra->HasType(kExtraData_Worn) || extra->HasType(kExtraData_WornLeft)))
				++worn;
		}
		return worn;
	}

	std::vector<std::pair<TESForm*, int>> CarriedCounts(TESObjectREFR* ref)
	{
		std::vector<std::pair<TESForm*, int>> counts;
		ExtraContainerChanges* changes = ref ? ExtraContainerChanges::GetForRef(ref) : nullptr;
		if (!changes || !changes->data || !changes->data->objList)
			return counts;
		for (auto it = changes->data->objList->Begin(); !it.End(); ++it)
		{
			TESForm* item = it.Get() ? it.Get()->type : nullptr;
			if (!item || std::any_of(counts.begin(), counts.end(), [item](const auto& c) { return c.first == item; }))
				continue;
			counts.emplace_back(item, ItemCount(ref, item->refID));
		}
		return counts;
	}

	void SetQuestConditions(ConditionEval stageDone, ConditionEval completed, ConditionEval running,
		ConditionEval stage)
	{
		g_getStage = stage;
		g_getStageDone = stageDone;
		g_getQuestCompleted = completed;
		g_getQuestRunning = running;
	}

	// Load-order index of an active plugin file, or 0xFF. (DataHandler::GetModIndex
	// searches every file in Data, not the load order, so it can't build form IDs.)
	UInt8 LoadOrderIndex(const std::string& mod)
	{
		DataHandler* data = DataHandler::Get();
		for (UInt32 i = 0; i < data->GetActiveModCount(); ++i)
		{
			if (!_stricmp(data->GetNthModName(i), mod.c_str()))
				return static_cast<UInt8>(i);
		}
		return 0xFF;
	}

	TESForm* FormByKey(const json& key)
	{
		if (!key.is_object())
			return nullptr;
		const UInt8 modIndex = LoadOrderIndex(key.value("mod", ""));
		if (modIndex == 0xFF)
			return nullptr;  // not loaded (e.g. a DLC the player does not have)
		return LookupFormByID((static_cast<UInt32>(modIndex) << 24) | (key.value("id", 0u) & 0x00FFFFFF));
	}

	bool IsInventoryItem(const TESForm* form)
	{
		if (!form)
			return false;
		switch (form->typeID)
		{
		case kFormType_TESObjectWEAP: case kFormType_AlchemyItem: case kFormType_TESAmmo:
		case kFormType_TESObjectMISC: case kFormType_TESObjectARMO: case kFormType_TESObjectBOOK:
		case kFormType_TESKey:
			return true;
		default:
			return false;
		}
	}

	void WatchQuests(const json& keys)
	{
		g_watchedQuests.clear();
		for (const json& key : keys)
		{
			TESForm* form = FormByKey(key);
			if (form && form->typeID == kFormType_TESQuest)
				g_watchedQuests.push_back(static_cast<TESQuest*>(form));
		}
		_MESSAGE("watching %u quests", static_cast<UInt32>(g_watchedQuests.size()));
	}

	json QuestStates()
	{
		// The quests lore depends on, plus every quest the player has had an objective of (the Pip-Boy's
		// list), with each objective's state: bit 0 shown, bit 1 done.
		std::vector<TESQuest*> quests(g_watchedQuests);
		std::vector<std::pair<TESQuest*, json>> objectives;
		if (PlayerCharacter* player = PlayerCharacter::GetSingleton())
		{
			for (auto it = player->questObjectiveList.Begin(); !it.End(); ++it)
			{
				BGSQuestObjective* objective = it.Get();
				TESQuest* quest = objective ? objective->quest : nullptr;
				if (!quest)
					continue;
				if (std::find(quests.begin(), quests.end(), quest) == quests.end())
					quests.push_back(quest);
				auto entry = std::find_if(objectives.begin(), objectives.end(),
					[quest](const auto& o) { return o.first == quest; });
				if (entry == objectives.end())
				{
					objectives.emplace_back(quest, json::array());
					entry = objectives.end() - 1;
				}
				entry->second.push_back({objective->objectiveId, objective->status});
			}
		}

		json states = json::array();
		for (TESQuest* quest : quests)
		{
			json done = json::array();
			for (auto it = quest->stages.Begin(); !it.End(); ++it)
			{
				const TESQuest::StageInfo* stage = it.Get();
				if (stage && Evaluate(g_getStageDone, quest, reinterpret_cast<void*>(static_cast<UInt32>(stage->stage))))
					done.push_back(stage->stage);
			}
			states.push_back({
				{"key", FormKey(quest)},
				{"done", std::move(done)},
				{"completed", Evaluate(g_getQuestCompleted, quest)},
				{"running", Evaluate(g_getQuestRunning, quest)},
				// The stage it is at now (GetStage): what the game's own dialogue conditions test.
				{"stage", static_cast<int>(ValueOf(g_getStage, quest))},
			});
			auto entry = std::find_if(objectives.begin(), objectives.end(),
				[quest](const auto& o) { return o.first == quest; });
			if (entry != objectives.end())
				states.back()["objectives"] = std::move(entry->second);
		}
		return states;
	}

	void SetActorConditions(ConditionEval dead, ConditionEval lineOfSight, ConditionEval inCombat,
		ConditionEval itemCount, ConditionEval sitting, ConditionEval actorValue, ConditionEval playerTeammate)
	{
		g_getDead = dead;
		g_getLineOfSight = lineOfSight;
		g_isInCombat = inCombat;
		g_getItemCount = itemCount;
		g_getSitting = sitting;
		g_getActorValue = actorValue;
		g_getPlayerTeammate = playerTeammate;
	}

	bool CanGesture(TESObjectREFR* ref)
	{
		if (!ref || ref->typeID != kFormType_Character)
			return false;  // creatures and robots have their own skeletons
		return !EvaluateOn(g_getSitting, ref) && !EvaluateOn(g_isInCombat, ref)
			&& !static_cast<Actor*>(ref)->IsWeaponOut();
	}

	TESObjectREFR* LivingActor(UInt32 refId)
	{
		TESForm* form = LookupFormByID(refId);
		if (!form || (form->typeID != kFormType_Character && form->typeID != kFormType_Creature))
			return nullptr;
		auto* ref = static_cast<TESObjectREFR*>(form);
		return EvaluateOn(g_getDead, ref) ? nullptr : ref;
	}

	int ItemCount(TESObjectREFR* ref, UInt32 formId)
	{
		TESForm* item = LookupFormByID(formId);
		double result = 0;
		if (!ref || !item || !g_getItemCount || !g_getItemCount(ref, item, nullptr, &result))
			return 0;
		return static_cast<int>(result);
	}

	namespace
	{
		// Actors in the high-process bucket within maxDistance of the player, with distances: the
		// living ones, or with `dead` the bodies (the dead stay in the bucket while their cell is loaded).
		// `center`: around whom (the player if null), never counting the player or `center` itself.
		std::vector<std::pair<float, TESObjectREFR*>> ActorsNearPlayer(float maxDistance, bool dead = false,
			TESObjectREFR* center = nullptr)
		{
			std::vector<std::pair<float, TESObjectREFR*>> found;
			PlayerCharacter* player = PlayerCharacter::GetSingleton();
			if (!player)
				return found;
			TESObjectREFR* from = center ? center : player;
			const auto& objects = g_processLists->objects;
			const UInt32 end = (std::min<UInt32>)(g_processLists->endOffsets[0], objects.firstFreeEntry);
			for (UInt32 i = g_processLists->beginOffsets[0]; i < end; ++i)
			{
				TESObjectREFR* ref = objects.data[i];
				if (!ref || ref == player || ref == from)
					continue;
				if (ref->typeID != kFormType_Character && ref->typeID != kFormType_Creature)
					continue;
				if (EvaluateOn(g_getDead, ref) != dead)
					continue;
				const float distance = GetDistance3D(from, ref);
				if (distance <= maxDistance)
					found.emplace_back(distance, ref);
			}
			return found;
		}

		bool FightsPlayer(TESObjectREFR* ref)
		{
			return EvaluateOn(g_isInCombat, ref)
				&& static_cast<Actor*>(ref)->GetCombatTarget() == PlayerCharacter::GetSingleton();
		}
	}

	std::vector<TESObjectREFR*> ActorsInCombat(float maxDistance, TESObjectREFR* center)
	{
		// Not filtered by combat target: GetCombatTarget doesn't always name the player even when
		// they are the one being shot at, and a truce should calm the whole scene anyway.
		std::vector<TESObjectREFR*> fighting;
		for (const auto& [distance, ref] : ActorsNearPlayer(maxDistance, false, center))
		{
			if (EvaluateOn(g_isInCombat, ref))
				fighting.push_back(ref);
		}
		return fighting;
	}

	void SetFactionConditions(ConditionEval reputation, ConditionEval reputationThreshold, ConditionEval factionAttack,
		ConditionEval factionMurder, ConditionEval enemyOfFaction)
	{
		g_getReputation = reputation;
		g_getReputationThreshold = reputationThreshold;
		g_getPCFactionAttack = factionAttack;
		g_getPCFactionMurder = factionMurder;
		g_getPCEnemyofFaction = enemyOfFaction;
	}

	void SetEscortLookup(EscortLookup lookup)
	{
		g_escortOf = lookup;
	}

	int SleepState(TESObjectREFR* ref)
	{
		return ref ? static_cast<int>(StateOf(g_getSleeping, ref, -1)) : -1;
	}

	void SetActorExtras(ActorExtras extras)
	{
		g_actorExtras = extras;
	}

	void SetStateConditions(ConditionEval currentAIProcedure, ConditionEval healthPercentage,
		ConditionEval sleeping)
	{
		g_getCurrentAIProcedure = currentAIProcedure;
		g_getHealthPercentage = healthPercentage;
		g_getSleeping = sleeping;
	}

	std::vector<TESFaction*> FactionsOf(TESObjectREFR* ref)
	{
		std::vector<TESFaction*> factions;
		if (!ref || !ref->baseForm || ref->baseForm->typeID != kFormType_TESNPC)
			return factions;
		for (auto it = static_cast<TESNPC*>(ref->baseForm)->baseData.factionList.Begin(); !it.End(); ++it)
		{
			if (it.Get() && it.Get()->faction)
				factions.push_back(it.Get()->faction);
		}
		return factions;
	}

	bool PlayerAttacked(TESFaction* faction)
	{
		return EvaluateOn(g_getPCFactionAttack, PlayerCharacter::GetSingleton(), faction);
	}

	bool PlayerMurdered(TESFaction* faction)
	{
		return EvaluateOn(g_getPCFactionMurder, PlayerCharacter::GetSingleton(), faction);
	}

	TESReputation* ReputationOf(TESObjectREFR* ref)
	{
		for (TESFaction* faction : FactionsOf(ref))
		{
			if (faction->reputation)
				return faction->reputation;
		}
		return nullptr;
	}

	std::vector<TESObjectREFR*> ActorsAround(float maxDistance, TESObjectREFR* center)
	{
		std::vector<TESObjectREFR*> actors;
		for (const auto& [distance, ref] : ActorsNearPlayer(maxDistance, false, center))
			actors.push_back(ref);
		return actors;
	}

	bool InCombat(TESObjectREFR* ref)
	{
		return EvaluateOn(g_isInCombat, ref);
	}

	bool IsPlayerTeammate(TESObjectREFR* ref)
	{
		return EvaluateOn(g_getPlayerTeammate, ref);
	}

	int ActorValue(TESObjectREFR* ref, UInt32 code)
	{
		double result = 0;
		if (!ref || !g_getActorValue || !g_getActorValue(ref, reinterpret_cast<void*>(code), nullptr, &result))
			return 0;
		return static_cast<int>(result);
	}

	namespace
	{
		// What a door or a map marker is called, for leading someone there; "" for anything else.
		std::string PlaceName(TESObjectREFR* ref, TESObjectCELL* here, const char*& kind)
		{
			if (auto* teleport = static_cast<ExtraTeleport*>(ref->extraDataList.GetByType(kExtraData_Teleport)))
			{
				TESObjectREFR* other = teleport->data ? teleport->data->linkedDoor : nullptr;
				TESObjectCELL* there = other ? other->parentCell : nullptr;
				if (!there || there == here)
					return {};
				kind = "door";
				std::string name = NameOf(there);
				if (name.empty() && there->worldSpace)  // a door out to the open: named after the world
					name = NameOf(reinterpret_cast<TESForm*>(there->worldSpace));
				return name;
			}
			if (auto* marker = reinterpret_cast<ExtraMapMarker*>(ref->extraDataList.GetByType(kExtraData_MapMarker)))
			{
				if (!marker->data || !marker->data->fullName.name.m_data || !marker->data->fullName.name.m_dataLen)
					return {};
				kind = "marker";
				return ToUtf8(marker->data->fullName.name.m_data);
			}
			return {};
		}

		// The player's cell, and in the open the cells around it (2 each way: what the game keeps loaded).
		std::vector<TESObjectCELL*> CellsAround(TESObjectCELL* cell)
		{
			std::vector<TESObjectCELL*> cells;
			if (!cell)
				return cells;
			TESWorldSpace* world = cell->worldSpace;
			if (!world || !world->cellMap || !cell->cellData)
			{
				cells.push_back(cell);
				return cells;
			}
			const SInt32 x = static_cast<SInt32>(cell->cellData->x), y = static_cast<SInt32>(cell->cellData->y);
			for (SInt32 dx = -2; dx <= 2; ++dx)
			{
				for (SInt32 dy = -2; dy <= 2; ++dy)
				{
					const UInt32 key = (static_cast<UInt32>(x + dx) << 16) + (static_cast<UInt32>(y + dy) & 0xFFFF);
					if (TESObjectCELL* found = world->cellMap->Lookup(key))
						cells.push_back(found);
				}
			}
			return cells;
		}
	}

	TESObjectREFR* NearestOfBase(UInt32 baseId, float maxDistance)
	{
		PlayerCharacter* player = PlayerCharacter::GetSingleton();
		if (!player || !player->parentCell)
			return nullptr;
		TESObjectREFR* nearest = nullptr;
		float best = maxDistance;
		for (TESObjectCELL* cell : CellsAround(player->parentCell))
		{
			for (auto it = cell->objectList.Begin(); !it.End(); ++it)
			{
				TESObjectREFR* ref = it.Get();
				if (!ref || !ref->baseForm || ref->baseForm->refID != baseId || ref->IsDeleted() || (ref->flags & 0x800))
					continue;
				const float distance = GetDistance3D(player, ref);
				if (distance <= best)
				{
					best = distance;
					nearest = ref;
				}
			}
		}
		return nearest;
	}

	json NearbyPlaces(float maxDistance, UInt32 maxCount)
	{
		json places = json::array();
		PlayerCharacter* player = PlayerCharacter::GetSingleton();
		if (!player || !player->parentCell)
			return places;
		struct Place { float distance; TESObjectREFR* ref; const char* kind; };
		std::unordered_map<std::string, Place> nearest;
		for (TESObjectCELL* cell : CellsAround(player->parentCell))
		{
			for (auto it = cell->objectList.Begin(); !it.End(); ++it)
			{
				TESObjectREFR* ref = it.Get();
				if (!ref || ref->IsDeleted() || (ref->flags & 0x800))  // 0x800: disabled
					continue;
				const char* kind = "";
				const std::string name = PlaceName(ref, player->parentCell, kind);
				if (name.empty())
					continue;
				const float distance = GetDistance3D(player, ref);
				if (distance > maxDistance)
					continue;
				auto found = nearest.find(name);
				if (found == nearest.end() || distance < found->second.distance)
					nearest[name] = {distance, ref, kind};
			}
		}
		std::vector<std::pair<std::string, Place>> sorted(nearest.begin(), nearest.end());
		std::sort(sorted.begin(), sorted.end(), [](const auto& a, const auto& b) { return a.second.distance < b.second.distance; });
		for (const auto& [name, place] : sorted)
		{
			if (places.size() >= maxCount)
				break;
			places.push_back({{"ref_id", place.ref->refID}, {"name", name}, {"kind", place.kind},
				{"distance", static_cast<int>(place.distance)}});
		}
		return places;
	}

	TESObjectREFR* PlaceRef(UInt32 refId)
	{
		TESForm* form = LookupFormByID(refId);
		if (!form || (form->typeID != kFormType_TESObjectREFR))
			return nullptr;
		return static_cast<TESObjectREFR*>(form);
	}

	json NearbyActors(float maxDistance, UInt32 maxCount)
	{
		auto found = ActorsNearPlayer(maxDistance);
		std::sort(found.begin(), found.end(), [](const auto& a, const auto& b) { return a.first < b.first; });
		if (found.size() > maxCount)
			found.resize(maxCount);

		json actors = json::array();
		for (const auto& [distance, ref] : found)
		{
			json actor = DescribeActor(ref);
			if (actor.is_null())
				continue;
			actor["distance"] = static_cast<int>(distance);
			actor["sees_player"] = EvaluateOn(g_getLineOfSight, ref, PlayerCharacter::GetSingleton());
			actors.push_back(std::move(actor));
		}
		return actors;
	}

	json NearbyBodies(float maxDistance, UInt32 maxCount)
	{
		auto found = ActorsNearPlayer(maxDistance, true);
		std::sort(found.begin(), found.end(), [](const auto& a, const auto& b) { return a.first < b.first; });
		if (found.size() > maxCount)
			found.resize(maxCount);
		json bodies = json::array();
		for (const auto& [distance, ref] : found)
		{
			TESForm* base = ref->baseForm;
			if (!base)
				continue;
			bodies.push_back({
				{"ref_id", ref->refID},
				{"name", NameOf(base)},
				{"kind", base->typeID == kFormType_TESNPC ? "npc" : "creature"},
				{"distance", static_cast<int>(distance)},
			});
		}
		return bodies;
	}

	json DescribeActor(TESObjectREFR* ref)
	{
		if (!ref || !ref->baseForm)
			return nullptr;

		TESForm* base = ref->baseForm;
		const bool isNpc = base->typeID == kFormType_TESNPC;
		const bool isCreature = base->typeID == kFormType_TESCreature;
		if (!isNpc && !isCreature)
			return nullptr;
		// The dead don't talk: a corpse under the crosshair must not become the one who answers.
		if (ref != PlayerCharacter::GetSingleton() && EvaluateOn(g_getDead, ref))
			return nullptr;

		auto* actor = static_cast<Actor*>(ref);  // NPC and creature references are Actors
		json wearing = json::array();
		for (TESForm* item : actor->GetEquippedItems())
		{
			if (item && item->typeID == kFormType_TESObjectARMO)
			{
				const std::string name = NameOf(item);
				if (!name.empty())
					wearing.push_back(name);
			}
		}
		TESObjectWEAP* weapon = actor->GetEquippedWeapon();
		// DefaultFollowPlayerClose (what "follow" gives them): following the player right now, whoever
		// told them to, so the companion can't lose track of a follower.
		constexpr UInt32 kFollowPlayerPackageId = 0x00119230;
		TESPackage* package = actor->baseProcess ? actor->baseProcess->GetCurrentPackage() : nullptr;

		json result = {
			{"ref_id", ref->refID},
			// The player's teammate (Boone, ED-E...): part of the player's party, not a bystander.
			// Byte 0x18D of Actor, as xNVSE's GameObjects.h notes it.
			{"teammate", *(reinterpret_cast<const UInt8*>(actor) + 0x18D) != 0},
			{"wearing", std::move(wearing)},
			{"weapon", weapon ? NameOf(reinterpret_cast<TESForm*>(weapon)) : std::string()},
			{"weapon_out", actor->IsWeaponOut()},
			{"caps", ItemCount(ref, 0x0000000F)},
			{"in_combat", EvaluateOn(g_isInCombat, ref)},
			{"fighting_player", FightsPlayer(ref)},
			{"follows_player", package && package->refID == kFollowPlayerPackageId},
			// What the AI is doing right now (16 FLEE, 35 FLEE_NON_COMBAT, 13 COMBAT, ...), how hurt they
			// are (0..1) and how brave (Confidence 0 cowardly .. 4 foolhardy): a fleeing NPC doesn't threaten.
			{"ai_procedure", static_cast<int>(StateOf(g_getCurrentAIProcedure, ref, -1))},
			{"health", StateOf(g_getHealthPercentage, ref, 1)},
			// Asleep in bed: doesn't overhear, and wakes up (the companion sends npc_wake) when spoken to.
			{"sleeping", static_cast<int>(StateOf(g_getSleeping, ref, 0)) == kSleepStateAsleep},
			{"confidence", ActorValue(ref, eActorVal_Confidence)},
			{"base_id", base->refID},
			{"base_key", FormKey(base)},
			{"name", NameOf(base)},
			{"kind", isNpc ? "npc" : "creature"},
			{"location", DescribeLocation(ref)},
			// Read at runtime rather than from the ESM: templated and levelled NPCs
			// get their voice from a template, and their base form is a runtime copy.
			{"voice_key", FormKey(reinterpret_cast<TESForm*>(static_cast<TESActorBase*>(base)->baseData.voiceType))},
		};

		// The player's party: what medicine, food and drink they carry, to patch the player up with.
		if (result["teammate"].get<bool>() || result["follows_player"].get<bool>())
			result["aid"] = AidCarried(ref, 10);

		// In a friend's co-op game an actor the host's game made is a local copy under another id: the
		// companion talks about the host's one, which every player's game knows.
		if (const UInt32 hostRef = coop::HostRefOf(ref->refID); hostRef != ref->refID)
			result["host_ref"] = hostRef;
		// Another co-op player's character, as co-op shows them here: a person, not an NPC.
		if (const int player = coop::PlayerIdOfRef(ref->refID); player >= 0)
			result["coop_player"] = player;
		if (g_escortOf)
		{
			const char* escort = g_escortOf(ref->refID);
			result["escort"] = escort ? fnvai::json(escort) : fnvai::json(nullptr);
		}

		if (isNpc)
		{
			auto* npc = static_cast<TESNPC*>(base);
			result["female"] = npc->baseData.IsFemale();
			result["race"] = NameOf(npc->race.race);
			result["factions"] = DescribeFactions(npc);
		}
		if (g_actorExtras)
			g_actorExtras(ref, result);
		return result;
	}
}
