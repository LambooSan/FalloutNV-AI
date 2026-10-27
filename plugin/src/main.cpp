// FNVAI: xNVSE plugin that lets NPCs talk through a language model.
//
// The plugin itself stays thin: it reads game state, forwards it to the
// companion process (see companion/), and shows what comes back. All model,
// memory and voice work happens in the companion.

#include "Audio.h"
#include "Bridge.h"
#include "GameContext.h"

#include "CommandTable.h"
#include "GameAPI.h"
#include "GameObjects.h"
#include "GameOSDepend.h"
#include "GameSettings.h"
#include "GameUI.h"
#include "ParamInfos.h"
#include "PluginAPI.h"

#include <algorithm>
#include <filesystem>
#include <iterator>
#include <unordered_map>

IDebugLog gLog("FNVAI.log");

namespace
{
	constexpr UInt32 kPluginVersion = 1;
	constexpr int kProtocolVersion = 1;

	// Development opcode range from the xNVSE example. A real range must be
	// requested from the xNVSE team before the first public release.
	constexpr UInt32 kOpcodeBase = 0x2000;

	PluginHandle g_pluginHandle = kPluginHandle_Invalid;
	NVSEMessagingInterface* g_messaging = nullptr;
	NVSEScriptInterface* g_script = nullptr;
	NVSEConsoleInterface* g_console = nullptr;

	fnvai::Bridge g_bridge;
	std::string g_host = "127.0.0.1";
	UInt16 g_port = 8765;
	UInt32 g_nextRequestId = 1;

	// Push-to-talk key as an xNVSE/DirectInput key code (same numbering as
	// IsKeyPressed and MCM): keyboard DIK_* scan codes, mouse buttons from 256
	// (256 left, 257 right, 258 middle, 259 Mouse4, 260 Mouse5).
	// The game owns the mouse through DirectInput, so Windows' GetAsyncKeyState
	// does not see held mouse buttons; xNVSE's DirectInput hook does.
	UInt32 g_pushToTalkKey = 48;  // B
	bool g_pushToTalkHeld = false;

	// Actors within this distance are reported with every line; the companion decides
	// who actually hears it. Game units: 1000 is about 14 m.
	float g_scanRadius = 2000.0f;
	constexpr UInt32 kMaxNearby = 12;
	Cmd_Eval g_isKeyPressed = nullptr;
	constexpr UInt32 kKeyFlag_RawState = 1 << 1;  // physical state, even if a script disabled the key

	// Settings live next to the DLL in Data\NVSE\Plugins\FNVAI.ini.
	void LoadSettings()
	{
		HMODULE self = nullptr;
		GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
			reinterpret_cast<LPCSTR>(&LoadSettings), &self);
		char dllPath[MAX_PATH];
		GetModuleFileNameA(self, dllPath, MAX_PATH);
		const std::string ini = std::filesystem::path(dllPath).replace_extension(".ini").string();

		char host[64];
		GetPrivateProfileStringA("Companion", "Host", g_host.c_str(), host, sizeof(host), ini.c_str());
		g_host = host;
		g_port = static_cast<UInt16>(GetPrivateProfileIntA("Companion", "Port", g_port, ini.c_str()));
		fnvai::SetGameCodePage(GetPrivateProfileIntA("Game", "CodePage", 1251, ini.c_str()));
		g_pushToTalkKey = GetPrivateProfileIntA("Voice", "PushToTalkKey", g_pushToTalkKey, ini.c_str());
		g_scanRadius = static_cast<float>(GetPrivateProfileIntA("Conversation", "ScanRadius",
			static_cast<int>(g_scanRadius), ini.c_str()));

		_MESSAGE("settings: %s, companion at %s:%u, push-to-talk key %u",
			ini.c_str(), g_host.c_str(), g_port, g_pushToTalkKey);
	}

	// The game window, so the companion can capture exactly that area for NPC vision.
	UInt32 GameWindow()
	{
		return (g_osGlobals && *g_osGlobals) ? reinterpret_cast<UInt32>((*g_osGlobals)->window) : 0;
	}

	bool GameHasFocus()
	{
		DWORD processId = 0;
		GetWindowThreadProcessId(GetForegroundWindow(), &processId);
		return processId == GetCurrentProcessId();
	}

	// The companion records the microphone itself; the plugin only says when
	// the key goes down (and who the player is looking at) and when it goes up.
	bool IsGameKeyDown(UInt32 key)
	{
		double result = 0;
		g_isKeyPressed(nullptr, reinterpret_cast<void*>(key), reinterpret_cast<void*>(kKeyFlag_RawState), &result);
		return result != 0;
	}

	void PollPushToTalk()
	{
		if (!g_pushToTalkKey || !g_isKeyPressed)
			return;
		const bool down = IsGameKeyDown(g_pushToTalkKey)
			&& GameHasFocus() && !ConsoleManager::GetSingleton()->IsConsoleOpen();
		if (down == g_pushToTalkHeld)
			return;
		g_pushToTalkHeld = down;
		_MESSAGE("push-to-talk %s", down ? "down" : "up");

		if (!down)
		{
			g_bridge.Send({{"type", "ptt_stop"}});
			return;
		}

		// The crosshair target may be null: the companion then picks someone nearby
		// (by name if the player says one, otherwise whoever is closest and facing them).
		if (!g_bridge.Send({
				{"type", "ptt_start"},
				{"request_id", g_nextRequestId++},
				{"npc", fnvai::DescribeActor(InterfaceManager::GetSingleton()->crosshairRef)},
				{"nearby", fnvai::NearbyActors(g_scanRadius, kMaxNearby)},
				{"player", fnvai::DescribePlayer()},
				{"quests", fnvai::QuestStates()},
				{"window", GameWindow()},
			}))
		{
			Console_Print("FNVAI: companion is not running (expected at %s:%u)", g_host.c_str(), g_port);
			g_pushToTalkHeld = false;
		}
	}

	// The game's Data folder as UTF-8; the companion reads the master files there.
	std::string DataDirUtf8()
	{
		wchar_t exePath[MAX_PATH];
		GetModuleFileNameW(nullptr, exePath, MAX_PATH);
		const std::u8string dataDir = (std::filesystem::path(exePath).parent_path() / L"Data").u8string();
		return {dataDir.begin(), dataDir.end()};
	}

	// Shows an NPC line in the corner notification area and in the console.
	void ShowLine(const std::string& speakerUtf8, const std::string& textUtf8)
	{
		const std::string line = fnvai::FromUtf8(speakerUtf8 + ": " + textUtf8);
		Console_Print("%s", line.c_str());
		QueueUIMessage(line.c_str(), 0, nullptr, nullptr, 6.0f, false);
	}

	// --- Barter watcher -----------------------------------------------------------------------
	// Trades happen in the game's own barter menu, which the companion can't see. When it closes,
	// report the merchant and how the player's caps changed, so the NPC remembers the purchase.
	UInt32 g_barterMerchant = 0;  // set when our "trade" action opens the menu
	bool g_barterOpen = false;
	UInt32 g_barterWith = 0;
	int g_capsBeforeBarter = 0;

	void PollBarter()
	{
		const bool open = InterfaceManager::IsMenuVisible(kMenuType_Barter);
		if (open == g_barterOpen)
			return;
		g_barterOpen = open;
		PlayerCharacter* player = PlayerCharacter::GetSingleton();
		if (open)
		{
			// Opened by our action, or through the game's own dialogue with whoever is in front of us.
			TESObjectREFR* facing = InterfaceManager::GetSingleton()->crosshairRef;
			g_barterWith = g_barterMerchant ? g_barterMerchant : (facing ? facing->refID : 0);
			g_barterMerchant = 0;
			g_capsBeforeBarter = fnvai::ItemCount(player, 0x0000000F);
			return;
		}
		const int change = fnvai::ItemCount(player, 0x0000000F) - g_capsBeforeBarter;
		_MESSAGE("barter with %08X closed, player caps %+d", g_barterWith, change);
		g_bridge.Send({{"type", "barter_done"}, {"ref_id", g_barterWith}, {"caps_change", change}});
	}

	// --- NPC actions --------------------------------------------------------------------------
	// The companion only names an action from this fixed list (plus a number); the script lines
	// themselves live here, so a model can never run arbitrary console commands.
	constexpr const char* kFollowPlayerPackage = "00119230";  // DefaultFollowPlayerClose, FalloutNV.esm
	// DefaultSandboxCurrentLocation256NoSleepNoWander: stay within ~3.7 m of where they stand, sitting
	// on a nearby chair or stool, leaning, idling; no wandering off, no sleeping.
	constexpr const char* kStayHerePackage = "00129114";
	constexpr UInt32 kCaps = 0x0000000F;
	constexpr int kMaxCaps = 5000;      // per action: a model can't drain or flood the player's wallet
	constexpr int kMaxItemCount = 20;   // per action

	bool Run(const char* line, TESObjectREFR* subject)
	{
		const bool ok = g_console && g_console->RunScriptLine2(line, subject, true);
		_MESSAGE("action line '%s' on %08X: %s", line, subject ? subject->refID : 0, ok ? "ok" : "FAILED");
		return ok;
	}

	bool MoveCaps(TESObjectREFR* from, TESObjectREFR* to, int amount)
	{
		char line[64];
		sprintf_s(line, "RemoveItem %08X %d", kCaps, amount);
		if (!Run(line, from))
			return false;
		sprintf_s(line, "AddItem %08X %d", kCaps, amount);
		return Run(line, to);
	}

	// Hands `count` of `item` from the NPC to the player. Taken from the NPC's inventory as far as
	// it goes; the rest comes from the stash the lore says they have (e.g. Easy Pete's dynamite).
	bool HandOver(TESObjectREFR* npc, TESForm* item, int count)
	{
		char line[64];
		const int carried = (std::min)(count, fnvai::ItemCount(npc, item->refID));
		if (carried > 0)
		{
			sprintf_s(line, "RemoveItem %08X %d", item->refID, carried);
			Run(line, npc);
		}
		sprintf_s(line, "AddItem %08X %d", item->refID, count);
		return Run(line, PlayerCharacter::GetSingleton());
	}

	// Every action the companion sent gets exactly one result, in order, so it can tell the NPC
	// what actually happened.
	bool ReportAction(const fnvai::json& message, bool ok, const char* reason = "")
	{
		g_bridge.Send({
			{"type", "action_result"},
			{"ref_id", message.value("ref_id", 0u)},
			{"action", message.value("action", "")},
			{"ok", ok},
			{"reason", reason},
		});
		return ok;
	}

	bool RunAction(const fnvai::json& message)
	{
		const std::string action = message.value("action", "");
		TESObjectREFR* npc = fnvai::LivingActor(message.value("ref_id", 0u));
		if (!npc)
		{
			_WARNING("action %s: %08X is not a living actor", action.c_str(), message.value("ref_id", 0u));
			return ReportAction(message, false, "npc_gone");
		}
		TESObjectREFR* player = PlayerCharacter::GetSingleton();
		const int amount = (std::max)(0, (std::min)(message.value("amount", 0), kMaxCaps));
		const int count = (std::max)(1, (std::min)(message.value("count", 1), kMaxItemCount));
		TESForm* item = fnvai::FormByKey(message.value("item", fnvai::json()));
		const bool needsItem = action == "sell" || action == "give_item";
		if (needsItem && !fnvai::IsInventoryItem(item))
		{
			_WARNING("action %s: item is not an inventory object", action.c_str());
			return ReportAction(message, false, "no_such_item");
		}

		if (action == "follow")
		{
			return ReportAction(message, Run((std::string("AddScriptPackage ") + kFollowPlayerPackage).c_str(), npc));
		}
		else if (action == "stay")
		{
			Run((std::string("AddScriptPackage ") + kStayHerePackage).c_str(), npc);
			return ReportAction(message, Run("EvaluatePackage", npc));
		}
		else if (action == "stop")
		{
			Run("StopCombat", npc);
			Run("RemoveScriptPackage", npc);
			return ReportAction(message, Run("EvaluatePackage", npc));
		}
		else if (action == "make_peace")
		{
			// Everyone around who is fighting the player stands down, not just the speaker, and the
			// alarm about the player is cleared so the town doesn't pick the fight up again.
			std::vector<TESObjectREFR*> fighting = fnvai::ActorsInCombat(g_scanRadius);
			if (std::find(fighting.begin(), fighting.end(), npc) == fighting.end())
				fighting.push_back(npc);
			for (TESObjectREFR* actor : fighting)
				Run("StopCombat", actor);
			Run("StopCombatAlarmOnActor", player);
			_MESSAGE("make_peace: %u actors stood down", static_cast<UInt32>(fighting.size()));
			return ReportAction(message, true);
		}
		else if (action == "attack")
		{
			return ReportAction(message, Run("StartCombat player", npc));
		}
		else if (action == "trade")
		{
			g_barterMerchant = npc->refID;  // so the barter watcher knows who the player traded with
			return ReportAction(message, Run("ShowBarterMenu", npc));
		}
		else if (action == "give_caps")
		{
			const int given = (std::min)(amount, fnvai::ItemCount(npc, kCaps));
			if (given <= 0)
				return ReportAction(message, false, "npc_has_no_caps");
			return ReportAction(message, MoveCaps(npc, player, given));
		}
		else if (action == "take_caps")
		{
			if (amount <= 0)
				return ReportAction(message, false, "failed");
			if (fnvai::ItemCount(player, kCaps) < amount)
				return ReportAction(message, false, "player_lacks_caps");
			return ReportAction(message, MoveCaps(player, npc, amount));
		}
		else if (action == "sell")
		{
			if (amount > 0 && fnvai::ItemCount(player, kCaps) < amount)
				return ReportAction(message, false, "player_lacks_caps");
			if (amount > 0 && !MoveCaps(player, npc, amount))
				return ReportAction(message, false, "failed");
			return ReportAction(message, HandOver(npc, item, count));
		}
		else if (action == "give_item")
		{
			return ReportAction(message, HandOver(npc, item, count));
		}
		_WARNING("unknown action '%s'", action.c_str());
		return ReportAction(message, false, "unknown_action");
	}

	// {"type": "npc_actions", "ref_id": .., "actions": [{action, item, count, amount}, ...]}: run in
	// order and stop at the first that fails (no truce if the payoff didn't go through).
	void RunActions(const fnvai::json& message)
	{
		bool ok = true;
		for (const fnvai::json& step : message.value("actions", fnvai::json::array()))
		{
			fnvai::json action = step;
			action["ref_id"] = message.value("ref_id", 0u);
			if (ok)
				ok = RunAction(action);
			else
				ReportAction(action, false, "skipped");
		}
	}

	// --- Body language while an NPC's voice plays ---------------------------------------------
	// The companion says "this NPC talks for N more seconds" before each voiced clip. Meanwhile
	// the NPC looks at the player and, if standing and unarmed, gestures now and then. The plugin
	// keeps the clock itself, so a lost connection can't leave anyone frozen mid-gesture.

	// Conversation gestures from FalloutNV.esm (IDLE forms, Characters\_Male\IdleAnims\talk_*.kf).
	constexpr const char* kTalkGestures[] = {
		"00026F96",  // TalkToPlayerLHCasualA124
		"00026F9A",  // TalkToPlayerLHCasualC110
		"00026F9C",  // TalkToPlayerLHCasualD110
		"00026F99",  // LooseTalkToPlayerRHCasualB100
		"00026F9D",  // LooseTalkToPlayerRHCasualD110
		"00026F9E",  // LooseTalkToPlayerLHCasualE100
		"0001E5F4",  // LooseTalkHeadNodNeutral
	};
	constexpr ULONGLONG kGestureEveryMs = 4500;
	constexpr ULONGLONG kLingerMs = 400;  // keep looking a moment after the voice stops

	struct Speaking
	{
		ULONGLONG until = 0;
		ULONGLONG nextGesture = 0;
		bool gestures = false;
	};
	std::unordered_map<UInt32, Speaking> g_speaking;

	void StartSpeaking(UInt32 refId, double seconds)
	{
		TESObjectREFR* npc = fnvai::LivingActor(refId);
		if (!npc)
			return;
		const ULONGLONG now = GetTickCount64();
		seconds = (std::max)(0.0, (std::min)(seconds, 60.0));
		auto [it, started] = g_speaking.try_emplace(refId);
		Speaking& speaking = it->second;
		speaking.until = (std::max)(speaking.until, now + static_cast<ULONGLONG>(seconds * 1000) + kLingerMs);
		if (started)
		{
			Run("Look player", npc);
			speaking.gestures = fnvai::CanGesture(npc);
			speaking.nextGesture = now;
		}
	}

	void UpdateSpeaking()
	{
		const ULONGLONG now = GetTickCount64();
		for (auto it = g_speaking.begin(); it != g_speaking.end();)
		{
			TESObjectREFR* npc = fnvai::LivingActor(it->first);
			Speaking& speaking = it->second;
			if (!npc || now >= speaking.until)
			{
				if (npc)
					Run("StopLook", npc);
				it = g_speaking.erase(it);
				continue;
			}
			if (speaking.gestures && now >= speaking.nextGesture)
			{
				const char* gesture = kTalkGestures[now % std::size(kTalkGestures)];
				Run((std::string("PlayIdle ") + gesture).c_str(), npc);
				speaking.nextGesture = now + kGestureEveryMs;
			}
			++it;
		}
	}

	// --- NPC voices played in the game ---------------------------------------------------------
	bool g_audioReady = false;
	float g_gameVoiceVolume = 1.0f;
	ULONGLONG g_volumeReadAt = 0;

	// Menus during which the game world stands still, so a voice shouldn't keep going.
	bool GamePaused()
	{
		for (UInt32 menu : {kMenuType_Start, kMenuType_Loading, kMenuType_Inventory, kMenuType_Stats,
				kMenuType_Map, kMenuType_SleepWait, kMenuType_LevelUp, kMenuType_Tutorial, kMenuType_Book})
		{
			if (InterfaceManager::IsMenuVisible(menu))
				return true;
		}
		return false;
	}

	float GameVoiceVolume()
	{
		const ULONGLONG now = GetTickCount64();
		if (now - g_volumeReadAt > 2000)  // the player may move the sliders in the settings
		{
			double master = 1.0, voice = 1.0;
			GetNumericIniSetting("fDefaultMasterVolume:Audio", &master);
			GetNumericIniSetting("fDefaultVoiceVolume:Audio", &voice);
			g_gameVoiceVolume = static_cast<float>(master * voice);
			g_volumeReadAt = now;
		}
		return g_gameVoiceVolume;
	}

	bool SpeakerPosition(std::uint32_t refId, fnvai::audio::Position& out)
	{
		TESObjectREFR* npc = fnvai::LivingActor(refId);
		if (!npc)
			return false;
		out = {npc->posX, npc->posY, npc->posZ};
		return true;
	}

	void UpdateAudio()
	{
		PlayerCharacter* player = PlayerCharacter::GetSingleton();
		if (!g_audioReady || !player)
			return;
		const fnvai::audio::Frame frame{
			{player->posX, player->posY, player->posZ}, player->rotZ, GameVoiceVolume(), GamePaused()};
		if (auto started = fnvai::audio::Update(frame, &SpeakerPosition))
			StartSpeaking(started->refId, started->seconds);  // look and gesture exactly while the voice plays
	}

	void QueueVoice(const fnvai::json& message)
	{
		const std::string path = message.value("path", "");
		const int length = MultiByteToWideChar(CP_UTF8, 0, path.c_str(), -1, nullptr, 0);
		std::wstring widePath(length > 0 ? length - 1 : 0, L'\0');
		MultiByteToWideChar(CP_UTF8, 0, path.c_str(), -1, widePath.data(), length);
		if (!fnvai::audio::Enqueue(message.value("ref_id", 0u), widePath, message.value("volume", 1.0f)))
			_WARNING("could not play voice clip %s", path.c_str());
	}

	// Called every frame on the game thread: handles whatever the companion sent.
	void ProcessIncoming()
	{
		for (const fnvai::json& message : g_bridge.TakeIncoming())
		{
			const std::string type = message.value("type", "");
			if (type == "npc_say")
			{
				ShowLine(message.value("speaker", "?"), message.value("text", ""));
			}
			else if (type == "player_said")
			{
				// Console only: corner notifications play one at a time, and the
				// NPC's answer should not wait behind the player's own words.
				const std::string text = fnvai::FromUtf8("> " + message.value("text", ""));
				Console_Print("%s", text.c_str());
			}
			else if (type == "npc_actions")
			{
				RunActions(message);
			}
			else if (type == "npc_speech")
			{
				// Voice played by the companion itself: it says how long the NPC talks.
				StartSpeaking(message.value("ref_id", 0u), message.value("seconds", 0.0));
			}
			else if (type == "npc_audio")
			{
				QueueVoice(message);
			}
			else if (type == "npc_audio_stop")
			{
				fnvai::audio::StopAll();
			}
			else if (type == "watch_quests")
			{
				fnvai::WatchQuests(message.value("quests", fnvai::json::array()));
			}
			else if (type == "notice")
			{
				const std::string text = fnvai::FromUtf8(message.value("text", ""));
				QueueUIMessage(text.c_str(), 0, nullptr, nullptr, 2.0f, false);
			}
			else if (type == "error")
			{
				const std::string text = fnvai::FromUtf8("FNVAI: " + message.value("text", "unknown error"));
				Console_Print("%s", text.c_str());
				_WARNING("companion error: %s", message.value("text", "").c_str());
			}
		}
	}

	void MessageHandler(NVSEMessagingInterface::Message* msg)
	{
		switch (msg->type)
		{
		case NVSEMessagingInterface::kMessage_DeferredInit:
			// Game data is loaded now, so localized names can be read.
			g_bridge.SetHello({
				{"type", "hello"},
				{"protocol", kProtocolVersion},
				{"plugin_version", kPluginVersion},
				{"language_probe", fnvai::LanguageProbe()},
				{"data_dir", DataDirUtf8()},
				{"audio", g_audioReady},  // can play NPC voices in the game itself
			});
			g_bridge.Start(g_host, g_port);
			break;
		case NVSEMessagingInterface::kMessage_PostLoadGame:
			g_bridge.Send({{"type", "game_loaded"}, {"player", fnvai::DescribePlayer()}});
			break;
		case NVSEMessagingInterface::kMessage_MainGameLoop:
			PollPushToTalk();
			ProcessIncoming();
			UpdateAudio();
			UpdateSpeaking();
			PollBarter();
			break;
		case NVSEMessagingInterface::kMessage_ExitGame:
			g_bridge.Stop();
			fnvai::audio::Shutdown();
			break;
		default:
			break;
		}
	}
}

// AISay "text"
// Says something to an NPC. Targets the reference it is called on (e.g. the
// one selected in the console), otherwise whoever is under the crosshair.
bool Cmd_AISay_Execute(COMMAND_ARGS)
{
	*result = 0;
	char text[0x400]{};
	if (!g_script->ExtractArgsEx(EXTRACT_ARGS_EX, &text))
		return true;

	TESObjectREFR* target = thisObj;
	if (!target)
		target = InterfaceManager::GetSingleton()->crosshairRef;

	const bool sent = g_bridge.Send({
		{"type", "player_say"},
		{"request_id", g_nextRequestId++},
		{"text", fnvai::ToUtf8(text)},
		{"npc", fnvai::DescribeActor(target)},  // may be null: the companion picks someone nearby
		{"nearby", fnvai::NearbyActors(g_scanRadius, kMaxNearby)},
		{"player", fnvai::DescribePlayer()},
		{"quests", fnvai::QuestStates()},
		{"window", GameWindow()},
	});
	if (!sent)
		Console_Print("FNVAI: companion is not running (expected at %s:%u)", g_host.c_str(), g_port);

	*result = sent ? 1 : 0;
	return true;
}

DEFINE_COMMAND_PLUGIN(AISay, "Says something to an NPC through the AI companion", false, kParams_OneString)

bool NVSEPlugin_Query(const NVSEInterface* nvse, PluginInfo* info)
{
	info->infoVersion = PluginInfo::kInfoVersion;
	info->name = "FNVAI";
	info->version = kPluginVersion;

	if (nvse->isEditor)
		return false;  // runtime only; the GECK does not need this plugin
	if (nvse->nvseVersion < PACKED_NVSE_VERSION)
	{
		_ERROR("xNVSE too old (got %08X, need %08X)", nvse->nvseVersion, PACKED_NVSE_VERSION);
		return false;
	}
	if (nvse->runtimeVersion < RUNTIME_VERSION_1_4_0_525 || nvse->isNogore)
	{
		_ERROR("unsupported game runtime %08X", nvse->runtimeVersion);
		return false;
	}
	return true;
}

bool NVSEPlugin_Load(NVSEInterface* nvse)
{
	_MESSAGE("FNVAI %u loading", kPluginVersion);

	g_pluginHandle = nvse->GetPluginHandle();
	g_script = static_cast<NVSEScriptInterface*>(nvse->QueryInterface(kInterface_Script));
	g_messaging = static_cast<NVSEMessagingInterface*>(nvse->QueryInterface(kInterface_Messaging));
	g_messaging->RegisterListener(g_pluginHandle, "NVSE", MessageHandler);

	LoadSettings();
	g_audioReady = fnvai::audio::Init();
	_MESSAGE("in-game voice playback: %s", g_audioReady ? "ready" : "unavailable (XAudio2 failed)");

	auto* commands = static_cast<NVSECommandTableInterface*>(nvse->QueryInterface(kInterface_CommandTable));
	auto evalOf = [commands](const char* name) -> Cmd_Eval {
		const CommandInfo* info = commands ? commands->GetByName(name) : nullptr;
		if (!info || !info->eval)
			_ERROR("%s not found", name);
		return info ? info->eval : nullptr;
	};
	g_isKeyPressed = evalOf("IsKeyPressed");
	fnvai::SetQuestConditions(evalOf("GetStageDone"), evalOf("GetQuestCompleted"), evalOf("GetQuestRunning"));
	fnvai::SetActorConditions(evalOf("GetDead"), evalOf("GetLOS"), evalOf("IsInCombat"), evalOf("GetItemCount"),
		evalOf("GetSitting"));
	g_console = static_cast<NVSEConsoleInterface*>(nvse->QueryInterface(kInterface_Console));

	nvse->SetOpcodeBase(kOpcodeBase);
	/*2000*/ nvse->RegisterCommand(&kCommandInfo_AISay);
	return true;
}
