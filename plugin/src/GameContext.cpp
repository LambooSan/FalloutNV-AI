#include "GameContext.h"

#include "GameAPI.h"
#include "GameData.h"
#include "GameForms.h"
#include "GameObjects.h"

#include <algorithm>
#include <vector>

namespace fnvai
{
	namespace
	{
		unsigned int g_codePage = 1251;

		ConditionEval g_getStageDone = nullptr;
		ConditionEval g_getQuestCompleted = nullptr;
		ConditionEval g_getQuestRunning = nullptr;
		std::vector<TESQuest*> g_watchedQuests;

		ConditionEval g_getDead = nullptr;
		ConditionEval g_getLineOfSight = nullptr;
		ConditionEval g_isInCombat = nullptr;
		ConditionEval g_getItemCount = nullptr;
		ConditionEval g_getSitting = nullptr;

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
				factions.push_back({
					{"name", NameOf(entry->faction)},
					{"key", FormKey(entry->faction)},
					{"rank", entry->rank},
				});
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
		return result;
	}

	void SetQuestConditions(ConditionEval stageDone, ConditionEval completed, ConditionEval running)
	{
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
		json states = json::array();
		for (TESQuest* quest : g_watchedQuests)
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
			});
		}
		return states;
	}

	void SetActorConditions(ConditionEval dead, ConditionEval lineOfSight, ConditionEval inCombat,
		ConditionEval itemCount, ConditionEval sitting)
	{
		g_getDead = dead;
		g_getLineOfSight = lineOfSight;
		g_isInCombat = inCombat;
		g_getItemCount = itemCount;
		g_getSitting = sitting;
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
		// Living actors in the high-process bucket within maxDistance of the player, with distances.
		std::vector<std::pair<float, TESObjectREFR*>> ActorsNearPlayer(float maxDistance)
		{
			std::vector<std::pair<float, TESObjectREFR*>> found;
			PlayerCharacter* player = PlayerCharacter::GetSingleton();
			if (!player)
				return found;
			const auto& objects = g_processLists->objects;
			const UInt32 end = (std::min<UInt32>)(g_processLists->endOffsets[0], objects.firstFreeEntry);
			for (UInt32 i = g_processLists->beginOffsets[0]; i < end; ++i)
			{
				TESObjectREFR* ref = objects.data[i];
				if (!ref || ref == player)
					continue;
				if (ref->typeID != kFormType_Character && ref->typeID != kFormType_Creature)
					continue;
				if (EvaluateOn(g_getDead, ref))
					continue;
				const float distance = GetDistance3D(player, ref);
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

	std::vector<TESObjectREFR*> ActorsInCombat(float maxDistance)
	{
		// Not filtered by combat target: GetCombatTarget doesn't always name the player even when
		// they are the one being shot at, and a truce should calm the whole scene anyway.
		std::vector<TESObjectREFR*> fighting;
		for (const auto& [distance, ref] : ActorsNearPlayer(maxDistance))
		{
			if (EvaluateOn(g_isInCombat, ref))
				fighting.push_back(ref);
		}
		return fighting;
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

		json result = {
			{"ref_id", ref->refID},
			{"wearing", std::move(wearing)},
			{"weapon", weapon ? NameOf(reinterpret_cast<TESForm*>(weapon)) : std::string()},
			{"weapon_out", actor->IsWeaponOut()},
			{"caps", ItemCount(ref, 0x0000000F)},
			{"in_combat", EvaluateOn(g_isInCombat, ref)},
			{"fighting_player", FightsPlayer(ref)},
			{"base_id", base->refID},
			{"base_key", FormKey(base)},
			{"name", NameOf(base)},
			{"kind", isNpc ? "npc" : "creature"},
			{"location", DescribeLocation(ref)},
			// Read at runtime rather than from the ESM: templated and levelled NPCs
			// get their voice from a template, and their base form is a runtime copy.
			{"voice_key", FormKey(reinterpret_cast<TESForm*>(static_cast<TESActorBase*>(base)->baseData.voiceType))},
		};

		if (isNpc)
		{
			auto* npc = static_cast<TESNPC*>(base);
			result["female"] = npc->baseData.IsFemale();
			result["race"] = NameOf(npc->race.race);
			result["factions"] = DescribeFactions(npc);
		}
		return result;
	}
}
