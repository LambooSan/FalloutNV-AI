// FNVAI: xNVSE plugin that lets NPCs talk through a language model.
//
// The plugin itself stays thin: it reads game state, forwards it to the
// companion process (see companion/), and shows what comes back. All model,
// memory and voice work happens in the companion.

#include "Audio.h"
#include "AutoStart.h"
#include "Bridge.h"
#include "Coop.h"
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
#include <cmath>
#include <cstring>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <unordered_map>
#include <vector>

// The last session's log is kept as FNVAI.previous.log: a problem is often noticed only after restarting
// the game, which would otherwise wipe what happened. (Runs before gLog opens the file: same unit, above it.)
static const bool g_previousLogKept = MoveFileExA("FNVAI.log", "FNVAI.previous.log", MOVEFILE_REPLACE_EXISTING);
IDebugLog gLog("FNVAI.log");

namespace
{
	void AdoptFollowers(const fnvai::json& actors);  // keeping followers following, below

	constexpr UInt32 kPluginVersion = 1;
	// 2: action results carry step_id and count (halves of co-op deals), actors carry escort.
	constexpr int kProtocolVersion = 2;

	// Where our script commands (AISay) are registered. Not the xNVSE example's shared 0x2000:
	// New Vegas Co-op registers its "Coop" command there, and two commands on one opcode break one
	// of them. A real range must still be requested from the xNVSE team before a public release;
	// until then [Plugin] OpcodeBase in FNVAI.ini moves it if another plugin uses this one.
	UInt32 g_opcodeBase = 0x3F80;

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
	constexpr UInt32 kMaxInventory = 300;  // items of the player's sent with a line, for "here, take this"
	constexpr float kPlaceRadius = 9000.0f;  // ~130 m: doors and map markers an NPC could lead the player to
	constexpr UInt32 kMaxPlaces = 15;
	Cmd_Eval g_isKeyPressed = nullptr;
	constexpr UInt32 kKeyFlag_RawState = 1 << 1;  // physical state, even if a script disabled the key
	std::string g_bystanderFile;  // see "One-on-one fights"
	// How often the companion gets a look around while nobody talks, so an NPC can speak up first.
	ULONGLONG g_lookAroundMs = 4000;  // 0 = NPCs never start a conversation
	ULONGLONG g_lookedAroundAt = 0;

	fnvai::autostart::Settings g_autoStart;  // [AutoStart]: the companion starts with the game

	// Settings live next to the DLL in Data\NVSE\Plugins\FNVAI.ini.
	void LoadSettings()
	{
		HMODULE self = nullptr;
		GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
			reinterpret_cast<LPCSTR>(&LoadSettings), &self);
		char dllPath[MAX_PATH];
		GetModuleFileNameA(self, dllPath, MAX_PATH);
		const std::string ini = std::filesystem::path(dllPath).replace_extension(".ini").string();
		g_bystanderFile = (std::filesystem::path(dllPath).parent_path() / "FNVAI_bystanders.txt").string();

		char host[64];
		GetPrivateProfileStringA("Companion", "Host", g_host.c_str(), host, sizeof(host), ini.c_str());
		g_host = host;
		g_port = static_cast<UInt16>(GetPrivateProfileIntA("Companion", "Port", g_port, ini.c_str()));
		fnvai::SetGameCodePage(GetPrivateProfileIntA("Game", "CodePage", 1251, ini.c_str()));
		g_pushToTalkKey = GetPrivateProfileIntA("Voice", "PushToTalkKey", g_pushToTalkKey, ini.c_str());
		g_scanRadius = static_cast<float>(GetPrivateProfileIntA("Conversation", "ScanRadius",
			static_cast<int>(g_scanRadius), ini.c_str()));
		g_lookAroundMs = GetPrivateProfileIntA("Conversation", "LookAroundSeconds",
			static_cast<int>(g_lookAroundMs / 1000), ini.c_str()) * 1000ULL;
		char opcode[16];
		GetPrivateProfileStringA("Plugin", "OpcodeBase", "", opcode, sizeof(opcode), ini.c_str());
		if (const unsigned long base = std::strtoul(opcode, nullptr, 0); base >= 0x2000 && base <= 0x7FFF)
			g_opcodeBase = base;  // "0x3F80" or decimal; below 0x2000 is the game's and xNVSE's own
		else if (opcode[0])
			_WARNING("ignoring OpcodeBase=%s (want 0x2000-0x7FFF)", opcode);

		g_autoStart = fnvai::autostart::Read(std::filesystem::path(dllPath).replace_extension(".ini"));

		_MESSAGE("settings: %s, companion at %s:%u, push-to-talk key %u, opcodes from %04X",
			ini.c_str(), g_host.c_str(), g_port, g_pushToTalkKey, g_opcodeBase);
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
		fnvai::json nearby = fnvai::NearbyActors(g_scanRadius, kMaxNearby);
		AdoptFollowers(nearby);
		if (!g_bridge.Send({
				{"type", "ptt_start"},
				{"request_id", g_nextRequestId++},
				{"npc", fnvai::DescribeActor(InterfaceManager::GetSingleton()->crosshairRef)},
				{"nearby", std::move(nearby)},
				{"bodies", fnvai::NearbyBodies(g_scanRadius, kMaxNearby)},
				{"places", fnvai::NearbyPlaces(kPlaceRadius, kMaxPlaces)},
				{"player", fnvai::DescribePlayer()},
				{"inventory", fnvai::PlayerInventory(kMaxInventory)},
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

	// The game copies console lines and corner notifications into fixed buffers of about 512 bytes
	// (a queued HUD message is char[0x204]); a longer line overruns them and crashes the game.
	constexpr size_t kMaxGameText = 400;

	// `text` (in the game's code page) cut into pieces of at most kMaxGameText bytes, at spaces where possible.
	std::vector<std::string> GamePieces(const std::string& text)
	{
		std::vector<std::string> pieces;
		size_t start = 0;
		while (text.size() - start > kMaxGameText)
		{
			size_t cut = text.rfind(' ', start + kMaxGameText);
			if (cut == std::string::npos || cut <= start)
				cut = start + kMaxGameText;
			pieces.push_back(text.substr(start, cut - start));
			start = cut;
			while (start < text.size() && text[start] == ' ')
				++start;
		}
		if (start < text.size() || pieces.empty())
			pieces.push_back(text.substr(start));
		return pieces;
	}

	void PrintToConsole(const std::string& text)
	{
		for (const std::string& piece : GamePieces(text))
			Console_Print("%s", piece.c_str());
	}

	void ShowNotification(const std::string& text, float seconds)
	{
		for (const std::string& piece : GamePieces(text))
			QueueUIMessage(piece.c_str(), 0, nullptr, nullptr, seconds, false);
	}

	// Shows an NPC line in the corner notification area and in the console.
	void ShowLine(const std::string& speakerUtf8, const std::string& textUtf8)
	{
		const std::string line = fnvai::FromUtf8(speakerUtf8 + ": " + textUtf8);
		PrintToConsole(line);
		ShowNotification(line, 6.0f);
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

	// --- Exchange watcher ---------------------------------------------------------------------
	// Our "share" action opens the NPC's pack in the game's container menu (as with a companion), and
	// the player moves whatever they like. When it closes, what left the player's inventory went to the
	// NPC: armour they got is put on and a weapon taken in hand. The companion hears what changed hands.
	constexpr ULONGLONG kShareOpenWaitMs = 3000;  // the menu didn't come up by then: it won't
	// OpenTeammateContainer from a plugin opens nothing for someone who isn't the player's teammate (from
	// the console it does). Not open after this long: they're made a teammate for the exchange, and
	// stop being one when it closes.
	constexpr ULONGLONG kShareAsTeammateAfterMs = 1000;
	constexpr UInt32 kTeammateFlag = 0x18D;  // Actor byte: the player's teammate (xNVSE GameObjects.h)
	bool Run(const char* line, TESObjectREFR* subject);
	UInt32 g_shareWith = 0;
	ULONGLONG g_shareAskedAt = 0;
	bool g_shareOpen = false;
	bool g_shareTriedTeammate = false;
	bool g_shareMadeTeammate = false;
	std::vector<std::pair<TESForm*, int>> g_shareBefore;

	bool IsTeammate(TESObjectREFR* actor)
	{
		return actor && *(reinterpret_cast<const UInt8*>(actor) + kTeammateFlag) != 0;
	}

	void EndShare()
	{
		if (g_shareMadeTeammate)
		{
			if (TESObjectREFR* npc = fnvai::LivingActor(g_shareWith))
				Run("SetPlayerTeammate 0", npc);
		}
		g_shareWith = 0;
		g_shareOpen = false;
		g_shareTriedTeammate = false;
		g_shareMadeTeammate = false;
		g_shareBefore.clear();
	}

	int CountIn(const std::vector<std::pair<TESForm*, int>>& counts, TESForm* item)
	{
		for (const auto& [form, count] : counts)
			if (form == item)
				return count;
		return 0;
	}

	fnvai::json ItemList(const std::vector<std::pair<TESForm*, int>>& items)
	{
		fnvai::json list = fnvai::json::array();
		for (const auto& [item, count] : items)
			list.push_back({{"name", fnvai::DisplayName(item)}, {"count", count}, {"key", fnvai::KeyOf(item)},
				{"kind", item->typeID == kFormType_TESObjectARMO ? "armor"
					: item->typeID == kFormType_TESObjectWEAP ? "weapon" : ""}});
		return list;
	}

	void PollShare()
	{
		if (!g_shareWith)
			return;
		const bool open = InterfaceManager::IsMenuVisible(kMenuType_Container);
		if (!g_shareOpen)
		{
			const ULONGLONG waited = GetTickCount64() - g_shareAskedAt;
			if (open)
				g_shareOpen = true;
			else if (!g_shareTriedTeammate && waited > kShareAsTeammateAfterMs)
			{
				g_shareTriedTeammate = true;
				TESObjectREFR* npc = fnvai::LivingActor(g_shareWith);
				if (npc && !IsTeammate(npc))
				{
					_MESSAGE("exchange with %08X: not a teammate, opening their pack as one", g_shareWith);
					g_shareMadeTeammate = Run("SetPlayerTeammate 1", npc);
					Run("OpenTeammateContainer", npc);
					g_shareAskedAt = GetTickCount64();
				}
			}
			else if (waited > kShareOpenWaitMs)
			{
				_WARNING("exchange with %08X: the container menu did not open", g_shareWith);
				g_bridge.Send({{"type", "exchange_done"}, {"ref_id", g_shareWith}, {"opened", false}});
				EndShare();
			}
			return;
		}
		if (open)
			return;
		// Closed: see what moved.
		PlayerCharacter* player = PlayerCharacter::GetSingleton();
		TESObjectREFR* npc = fnvai::LivingActor(g_shareWith);
		const auto after = fnvai::CarriedCounts(player);
		std::vector<std::pair<TESForm*, int>> given, taken;
		for (const auto& [item, count] : g_shareBefore)
			if (int left = CountIn(after, item); left < count && item->refID != 0x0000000F)
				given.emplace_back(item, count - left);
		for (const auto& [item, count] : after)
			if (int had = CountIn(g_shareBefore, item); count > had && item->refID != 0x0000000F)
				taken.emplace_back(item, count - had);
		if (npc)
		{
			for (const auto& [item, count] : given)
			{
				if (item->typeID == kFormType_TESObjectARMO || item->typeID == kFormType_TESObjectWEAP)
				{
					char line[64];
					sprintf_s(line, "EquipItem %08X", item->refID);
					Run(line, npc);
				}
			}
		}
		const int caps = fnvai::ItemCount(player, 0x0000000F) - CountIn(g_shareBefore, LookupFormByID(0x0000000F));
		_MESSAGE("exchange with %08X closed: %zu kinds given, %zu taken, caps %+d", g_shareWith, given.size(),
			taken.size(), caps);
		g_bridge.Send({{"type", "exchange_done"}, {"ref_id", g_shareWith}, {"opened", true},
			{"given", ItemList(given)}, {"taken", ItemList(taken)}, {"caps_change", caps}});
		EndShare();
	}

	// --- NPC actions --------------------------------------------------------------------------
	// The companion only names an action from this fixed list (plus a number); the script lines
	// themselves live here, so a model can never run arbitrary console commands.
	constexpr const char* kFollowPlayerPackage = "00119230";  // DefaultFollowPlayerClose, FalloutNV.esm
	// DefaultSandboxCurrentLocation256NoSleepNoWander: stay within ~3.7 m of where they stand, sitting
	// on a nearby chair or stool, leaning, idling; no wandering off, no sleeping.
	constexpr const char* kStayHerePackage = "00129114";
	// DefaultSleepAlways256, FalloutNV.esm: sleep in a bed within 256 units of where they are, any hour.
	constexpr const char* kSleepPackage = "00124AD2";
	constexpr UInt32 kSleepPackageId = 0x00124AD2;
	constexpr const char* kDrinkIdle = "00003BEA";  // BeerDrinkingStanding, FalloutNV.esm
	constexpr const char* kEatIdle = "00003BE3";    // EatIdles: the game picks one that fits (standing, sitting)
	constexpr UInt32 kPlayerRef = 0x14;
	constexpr UInt32 kCaps = 0x0000000F;

	NVSESerializationInterface* g_serialization = nullptr;

	// --- Camp: campfires and bedrolls ------------------------------------------------------------
	// A companion making camp lights the hardcore cooking fire, a step in front of them: the player cooks on
	// it as on any campfire in the wasteland. It burns out by itself after a night and is removed then. Never
	// more than a handful burn at once: lighting another puts out the oldest. A companion told to sleep where
	// there is no bed rolls out a bedroll instead ("Bedrolls" below). Both are kept in the save (co-save), so
	// they are cleared away in a loaded game too.
	//
	// In co-op they are placed in the host's game, where the NPCs live. The host's plugin reports what it
	// placed and where ("camp"); the companion passes that on to each friend's game ("camp_sync"), whose
	// plugin puts a copy of each in the same spot once its player is around there, and takes copies away
	// when the host's are gone. Co-op itself knows nothing of them.
	constexpr UInt32 kCampfireBaseId = 0x0013E3FA;  // CampfireCrafting01, FalloutNV.esm
	constexpr UInt32 kBedrollBaseId = 0x001347C9;   // NVBedrollL, FalloutNV.esm
	constexpr UInt32 kCampfiresRecord = 'CAMP';
	constexpr UInt32 kBedrollsRecord = 'BROL';
	constexpr UInt32 kMirrorsRecord = 'MIRR';
	constexpr double kCampfireBurnHours = 10.0;
	constexpr double kCampfireForgetHours = 72.0;  // not in memory this long after lighting: gone with its cell
	constexpr size_t kMaxCampfires = 6;
	constexpr size_t kMaxMirrors = 32;
	constexpr float kCampfireNearby = 1000.0f;     // ~14 m: one fire burns here already
	constexpr float kCampfireReported = 4000.0f;   // the companion hears of a fire this close (~57 m)
	constexpr float kMirrorReach = 8000.0f;        // a friend's game places a copy this close to its player
	constexpr ULONGLONG kCampfireCheckMs = 10000;
	constexpr ULONGLONG kMirrorCheckMs = 2000;
	constexpr ULONGLONG kCampReportMs = 30000;     // the host's list goes out this often even unchanged

	// Where something placed stands: enough for a friend's game to put its copy in the same spot.
	struct Spot
	{
		UInt32 space = 0;  // the interior cell, or the worldspace outside
		float x = 0, y = 0, z = 0;
		float angle = 0;   // degrees about z
	};
	struct Campfire
	{
		UInt32 ref = 0;
		double litAt = 0;  // game hours
		Spot spot;
	};
	struct Bedroll
	{
		UInt32 ref = 0;
		UInt32 owner = 0;  // whose bedroll item it was (FNVAI_Camping.esp), to give back; 0: the game's own
		Spot spot;
	};
	// A friend's copy of a campfire or bedroll in the host's game.
	struct Mirror
	{
		UInt32 local = 0;    // our copy; 0 until placed
		UInt32 base = 0;
		bool wanted = true;  // the host's still stands
		Spot spot;
	};

	std::vector<Campfire> g_campfires;
	std::unordered_map<UInt32, Bedroll> g_bedrolls;    // NPC ref (0x14: the player) -> the bedroll they rolled out
	int g_playerBedrollsHeld = -1;  // how many the player carried at the last look; -1: not counted yet
	std::vector<Bedroll> g_strayBedrolls;  // rolled up while their cell was unloaded: removed once it is back
	std::unordered_map<UInt32, ULONGLONG> g_wantsBed;  // NPC ref -> when told to sleep, until they find a bed
	std::unordered_map<UInt32, Mirror> g_mirrors;      // the host's ref -> our copy of it
	ULONGLONG g_campfiresCheckedAt = 0;
	ULONGLONG g_mirrorsCheckedAt = 0;
	ULONGLONG g_campReportedAt = 0;
	bool g_campChanged = true;  // the list the companion has is out of date
	Script* g_placeInFront = nullptr;
	Script* g_placeAtFeet = nullptr;
	Script* g_placeAt = nullptr;
	Script* g_putOut = nullptr;
	Script* g_hasNote = nullptr;
	bool g_campScriptsTried = false;

	// FNVAI_Camping.esp (companion/tools/build_camping_esp.py), if the player installed it: the bedroll as
	// an item to make (a recipe hunters teach) and carry. Without it a bedroll comes from nowhere.
	constexpr const char* kCampingEsp = "FNVAI_Camping.esp";
	constexpr UInt32 kBedrollItemId = 0x800;  // MISC FNVAICampBedroll
	constexpr UInt32 kBedrollNoteId = 0x801;  // NOTE FNVAICampRecipeBedrollNote

	TESForm* CampingForm(UInt32 id, UInt8 type)
	{
		TESForm* form = fnvai::FormByKey({{"mod", kCampingEsp}, {"id", id}});
		return form && form->typeID == type ? form : nullptr;
	}

	TESForm* BedrollItem()
	{
		return CampingForm(kBedrollItemId, kFormType_TESObjectMISC);
	}

	TESForm* BedrollNote()
	{
		return CampingForm(kBedrollNoteId, kFormType_BGSNote);
	}

	double GameHoursNow()
	{
		TESForm* days = LookupFormByID(0x00000039);  // GameDaysPassed
		return days && days->typeID == kFormType_TESGlobal ? static_cast<TESGlobal*>(days)->data * 24.0 : -1.0;
	}

	bool CampScripts()
	{
		if (!g_campScriptsTried && g_script)
		{
			g_campScriptsTried = true;
			g_placeInFront = g_script->CompileScript(
				"ref rBase\n"
				"ref rNew\n"
				"Begin Function {rBase}\n"
				"  set rNew to PlaceAtMe rBase 1 120 0\n"
				"  SetFunctionValue rNew\n"
				"End\n");
			g_placeAtFeet = g_script->CompileScript(
				"ref rBase\n"
				"ref rNew\n"
				"Begin Function {rBase}\n"
				"  set rNew to PlaceAtMe rBase 1 60 0\n"
				"  SetFunctionValue rNew\n"
				"End\n");
			g_placeAt = g_script->CompileScript(
				"ref rBase\n"
				"ref rNew\n"
				"float fX\n"
				"float fY\n"
				"float fZ\n"
				"float fAngle\n"
				"Begin Function {rBase, fX, fY, fZ, fAngle}\n"
				"  set rNew to PlaceAtMe rBase 1\n"
				"  rNew.SetPos x fX\n"
				"  rNew.SetPos y fY\n"
				"  rNew.SetPos z fZ\n"
				"  rNew.SetAngle z fAngle\n"
				"  SetFunctionValue rNew\n"
				"End\n");
			g_putOut = g_script->CompileScript(
				"Begin Function {}\n"
				"  Disable\n"
				"  MarkForDelete\n"
				"End\n");
			g_hasNote = g_script->CompileScript(
				"ref rNote\n"
				"Begin Function {rNote}\n"
				"  if GetHasNote rNote\n"
				"    SetFunctionValue 1\n"
				"  else\n"
				"    SetFunctionValue 0\n"
				"  endif\n"
				"End\n");
			if (!g_placeInFront || !g_placeAtFeet || !g_placeAt || !g_putOut)
				_ERROR("camp scripts could not be compiled: companions can't light fires or roll out bedrolls");
			if (!g_hasNote)
				_ERROR("GetHasNote script could not be compiled: the recipes the player knows aren't reported");
		}
		return g_placeInFront && g_placeAtFeet && g_placeAt && g_putOut;
	}

	bool PlayerHasNote(TESForm* note)
	{
		PlayerCharacter* player = PlayerCharacter::GetSingleton();
		NVSEArrayVarInterface::Element result;
		return note && player && (CampScripts(), g_hasNote)
			&& g_script->CallFunction(g_hasNote, player, nullptr, &result, 1, note) && result.GetNumber() != 0;
	}

	UInt32 FloatArg(float f)
	{
		UInt32 bits = 0;
		memcpy(&bits, &f, sizeof(bits));
		return bits;
	}

	UInt32 SpaceOf(const TESObjectREFR* ref)
	{
		const TESObjectCELL* cell = ref ? ref->parentCell : nullptr;
		if (!cell)
			return 0;
		if (cell->IsInterior())
			return cell->refID;
		const auto* world = reinterpret_cast<const TESForm*>(cell->worldSpace);
		return world ? world->refID : 0;
	}

	Spot SpotOf(const TESObjectREFR* ref)
	{
		return {SpaceOf(ref), ref->posX, ref->posY, ref->posZ, ref->rotZ * 57.2957795f};
	}

	bool SameSpace(const TESObjectREFR* a, const TESObjectREFR* b)
	{
		const UInt32 space = SpaceOf(a);
		return space && space == SpaceOf(b);
	}

	// How far `from` is from `spot`; a huge number when they are not in the same cell or worldspace.
	float DistanceTo(const TESObjectREFR* from, const Spot& spot)
	{
		if (!from || !spot.space || SpaceOf(from) != spot.space)
			return 1e30f;
		const float dx = from->posX - spot.x, dy = from->posY - spot.y, dz = from->posZ - spot.z;
		return sqrtf(dx * dx + dy * dy + dz * dz);
	}

	// Something placed, if it is in memory (its cell loaded or kept) and still made from `baseId`.
	TESObjectREFR* PlacedRef(UInt32 refId, UInt32 baseId)
	{
		TESForm* form = refId ? LookupFormByID(refId) : nullptr;
		if (!form || !form->GetIsReference())
			return nullptr;
		auto* ref = static_cast<TESObjectREFR*>(form);
		return ref->baseForm && ref->baseForm->refID == baseId && !ref->IsDeleted() ? ref : nullptr;
	}

	// False if it isn't in memory now (its cell unloaded), so it is still there.
	bool TakeAway(UInt32 refId, UInt32 baseId)
	{
		TESObjectREFR* ref = PlacedRef(refId, baseId);
		if (!ref || !CampScripts())
			return false;
		g_script->CallFunctionAlt(g_putOut, ref, 0);
		_MESSAGE("camp: %08X taken away", refId);
		return true;
	}

	// `baseId` (of `baseType`) placed by `by`: a step in front of them, or right at their feet; null if not.
	TESObjectREFR* PlaceBy(TESObjectREFR* by, UInt32 baseId, UInt8 baseType, bool atFeet)
	{
		TESForm* base = LookupFormByID(baseId);
		if (!base || base->typeID != baseType || !CampScripts())
			return nullptr;
		NVSEArrayVarInterface::Element result;
		if (!g_script->CallFunction(atFeet ? g_placeAtFeet : g_placeInFront, by, nullptr, &result, 1, base))
			return nullptr;
		TESForm* placed = result.GetTESForm();
		return placed && placed->GetIsReference() ? static_cast<TESObjectREFR*>(placed) : nullptr;
	}

	// The nearest campfire to `from` (ours, or a friend's copy of the host's) and how far it is; null if
	// none is in memory there.
	TESObjectREFR* NearestCampfire(const TESObjectREFR* from, float& distance)
	{
		TESObjectREFR* nearest = nullptr;
		auto consider = [&](UInt32 refId) {
			TESObjectREFR* ref = PlacedRef(refId, kCampfireBaseId);
			if (!ref || !SameSpace(from, ref))
				return;
			const float d = GetDistance3D(from, ref);
			if (!nearest || d < distance)
			{
				nearest = ref;
				distance = d;
			}
		};
		for (const Campfire& fire : g_campfires)
			consider(fire.ref);
		for (const auto& [host, mirror] : g_mirrors)
		{
			if (mirror.base == kCampfireBaseId && mirror.wanted)
				consider(mirror.local);
		}
		return nearest;
	}

	float CampfireNearPlayer()
	{
		const PlayerCharacter* player = PlayerCharacter::GetSingleton();
		float distance = 0;
		if (!player || !NearestCampfire(player, distance) || distance > kCampfireReported)
			return -1.0f;
		return distance;
	}

	// What the companion hears of the camp with each actor: for the player the nearest campfire ("campfire":
	// how far, or null; the key itself says this plugin can light one) and, with FNVAI_Camping.esp, the
	// recipes they know ("recipes"); for anyone the bedrolls they carry ("bedrolls").
	void CampExtras(TESObjectREFR* ref, fnvai::json& actor)
	{
		const bool isPlayer = ref == PlayerCharacter::GetSingleton();
		TESForm* item = BedrollItem();
		if (isPlayer)
		{
			const float distance = CampfireNearPlayer();
			actor["campfire"] = distance < 0 ? fnvai::json(nullptr) : fnvai::json(distance);
			if (item)
			{
				fnvai::json recipes = fnvai::json::array();
				if (PlayerHasNote(BedrollNote()))
					recipes.push_back("bedroll");
				actor["recipes"] = std::move(recipes);
			}
		}
		if (item)
		{
			const int carried = fnvai::ItemCount(ref, item->refID);
			if (carried > 0 || isPlayer)
				actor["bedrolls"] = carried;
		}
	}

	// "" when lit, else why not (the companion's words for it).
	std::string LightCampfire(TESObjectREFR* npc)
	{
		if (!npc->parentCell || npc->parentCell->IsInterior())
			return "indoors";
		float distance = 0;
		if (NearestCampfire(npc, distance) && distance <= kCampfireNearby)
			return "fire_burning";
		if (!LookupFormByID(kCampfireBaseId) || !CampScripts())
			return "no_campfire";
		const double hours = GameHoursNow();
		if (g_campfires.size() >= kMaxCampfires)
		{
			TakeAway(g_campfires.front().ref, kCampfireBaseId);
			g_campfires.erase(g_campfires.begin());
		}
		TESObjectREFR* placed = PlaceBy(npc, kCampfireBaseId, kFormType_TESObjectACTI, false);
		if (!placed)
			return "failed";
		g_campfires.push_back({placed->refID, hours < 0 ? 0 : hours, SpotOf(placed)});
		g_campChanged = true;
		_MESSAGE("campfire %08X lit by %08X", placed->refID, npc->refID);
		return "";
	}

	void BurnOutCampfires()
	{
		const ULONGLONG now = GetTickCount64();
		if (g_campfires.empty() || now - g_campfiresCheckedAt < kCampfireCheckMs)
			return;
		g_campfiresCheckedAt = now;
		const double hours = GameHoursNow();
		if (hours < 0)
			return;
		for (auto it = g_campfires.begin(); it != g_campfires.end();)
		{
			if (it->litAt > hours + 1)
				it->litAt = hours;  // the clock went back (a console SetGlobal): count from now
			const double burnt = hours - it->litAt;
			if ((burnt >= kCampfireBurnHours && PlacedRef(it->ref, kCampfireBaseId)) || burnt >= kCampfireForgetHours)
			{
				TakeAway(it->ref, kCampfireBaseId);
				it = g_campfires.erase(it);
				g_campChanged = true;
			}
			else
				++it;
		}
	}

	// --- Camp in co-op: the host's list, and a friend's copies --------------------------------------
	fnvai::json SpotJson(UInt32 ref, UInt32 base, const Spot& spot)
	{
		return {{"ref", ref}, {"base", base}, {"space", spot.space}, {"x", spot.x}, {"y", spot.y}, {"z", spot.z},
			{"angle", spot.angle}};
	}

	// What this game placed, for the companion to pass on to friends' games: when it changes, and now and
	// then anyway (a friend who joined later, a companion restarted).
	void ReportCamp()
	{
		const ULONGLONG now = GetTickCount64();
		if (!g_bridge.IsConnected() || (!g_campChanged && now - g_campReportedAt < kCampReportMs))
			return;
		g_campChanged = false;
		g_campReportedAt = now;
		fnvai::json objects = fnvai::json::array();
		for (const Campfire& fire : g_campfires)
			objects.push_back(SpotJson(fire.ref, kCampfireBaseId, fire.spot));
		for (const auto& [npc, bedroll] : g_bedrolls)
			objects.push_back(SpotJson(bedroll.ref, kBedrollBaseId, bedroll.spot));
		for (const Bedroll& stray : g_strayBedrolls)
			objects.push_back(SpotJson(stray.ref, kBedrollBaseId, stray.spot));
		g_bridge.Send({{"type", "camp"}, {"objects", std::move(objects)}});
	}

	// The host's list (camp_sync, in a friend's game): copies of what is new are placed once the player is
	// around there (TendMirrors), copies of what is gone are taken away.
	void OnCampSync(const fnvai::json& message)
	{
		std::unordered_map<UInt32, std::pair<UInt32, Spot>> hosts;
		for (const fnvai::json& object : message.value("objects", fnvai::json::array()))
		{
			if (!object.is_object())
				continue;
			const UInt32 ref = object.value("ref", 0u), base = object.value("base", 0u);
			if (!ref || (base != kCampfireBaseId && base != kBedrollBaseId))
				continue;  // only these two: a companion never places anything else in a game
			hosts[ref] = {base, {object.value("space", 0u), object.value("x", 0.0f), object.value("y", 0.0f),
				object.value("z", 0.0f), object.value("angle", 0.0f)}};
		}
		for (auto& [host, mirror] : g_mirrors)
		{
			const auto it = hosts.find(host);
			mirror.wanted = it != hosts.end() && it->second.first == mirror.base;
		}
		for (const auto& [host, object] : hosts)
		{
			if (!g_mirrors.count(host) && g_mirrors.size() < kMaxMirrors)
				g_mirrors[host] = {0, object.first, true, object.second};
		}
		g_mirrorsCheckedAt = 0;
	}

	void TendMirrors()
	{
		const ULONGLONG now = GetTickCount64();
		if (g_mirrors.empty() || now - g_mirrorsCheckedAt < kMirrorCheckMs)
			return;
		g_mirrorsCheckedAt = now;
		PlayerCharacter* player = PlayerCharacter::GetSingleton();
		if (!player || !player->parentCell)
			return;
		for (auto it = g_mirrors.begin(); it != g_mirrors.end();)
		{
			Mirror& mirror = it->second;
			TESObjectREFR* copy = PlacedRef(mirror.local, mirror.base);
			// Around there the copy's cell is loaded: if it isn't found, it isn't there (an older save).
			const bool around = DistanceTo(player, mirror.spot) <= kMirrorReach;
			if (!mirror.wanted)
			{
				if (copy)
					TakeAway(mirror.local, mirror.base);
				if (copy || around || !mirror.local)
				{
					it = g_mirrors.erase(it);
					continue;
				}
			}
			else if (!copy && around && CampScripts())
			{
				NVSEArrayVarInterface::Element result;
				TESForm* base = LookupFormByID(mirror.base);
				TESForm* placed = nullptr;
				if (base && g_script->CallFunction(g_placeAt, player, nullptr, &result, 5, base,
						FloatArg(mirror.spot.x), FloatArg(mirror.spot.y), FloatArg(mirror.spot.z),
						FloatArg(mirror.spot.angle)))
					placed = result.GetTESForm();
				mirror.local = placed && placed->GetIsReference() ? placed->refID : 0;
				_MESSAGE("camp: copy %08X of the host's %08X placed", mirror.local, it->first);
			}
			++it;
		}
	}

	// --- Camp in the co-save ------------------------------------------------------------------------
	void WriteSpot(const Spot& spot)
	{
		g_serialization->WriteRecordData(&spot.space, sizeof(spot.space));
		g_serialization->WriteRecordData(&spot.x, sizeof(spot.x));
		g_serialization->WriteRecordData(&spot.y, sizeof(spot.y));
		g_serialization->WriteRecordData(&spot.z, sizeof(spot.z));
		g_serialization->WriteRecordData(&spot.angle, sizeof(spot.angle));
	}
	constexpr UInt32 kSpotSize = sizeof(UInt32) + 4 * sizeof(float);

	Spot ReadSpot()
	{
		Spot spot;
		UInt32 space = 0;
		g_serialization->ReadRecordData(&space, sizeof(space));
		g_serialization->ReadRecordData(&spot.x, sizeof(spot.x));
		g_serialization->ReadRecordData(&spot.y, sizeof(spot.y));
		g_serialization->ReadRecordData(&spot.z, sizeof(spot.z));
		g_serialization->ReadRecordData(&spot.angle, sizeof(spot.angle));
		if (!g_serialization->ResolveRefID(space, &spot.space))  // load order may have changed
			spot.space = 0;
		return spot;
	}

	UInt32 ReadRef()
	{
		UInt32 ref = 0, resolved = 0;
		g_serialization->ReadRecordData(&ref, sizeof(ref));
		return ref && g_serialization->ResolveRefID(ref, &resolved) ? resolved : 0;
	}

	void SaveCamp()
	{
		g_serialization->OpenRecord(kCampfiresRecord, 1);
		for (const Campfire& fire : g_campfires)
		{
			g_serialization->WriteRecordData(&fire.ref, sizeof(fire.ref));
			g_serialization->WriteRecordData(&fire.litAt, sizeof(fire.litAt));
			WriteSpot(fire.spot);
		}
		g_serialization->OpenRecord(kBedrollsRecord, 1);
		for (const auto& [npc, bedroll] : g_bedrolls)
		{
			g_serialization->WriteRecordData(&npc, sizeof(npc));
			g_serialization->WriteRecordData(&bedroll.ref, sizeof(bedroll.ref));
			g_serialization->WriteRecordData(&bedroll.owner, sizeof(bedroll.owner));
			WriteSpot(bedroll.spot);
		}
		for (const Bedroll& stray : g_strayBedrolls)
		{
			const UInt32 nobody = 0;
			g_serialization->WriteRecordData(&nobody, sizeof(nobody));
			g_serialization->WriteRecordData(&stray.ref, sizeof(stray.ref));
			g_serialization->WriteRecordData(&stray.owner, sizeof(stray.owner));
			WriteSpot(stray.spot);
		}
		g_serialization->OpenRecord(kMirrorsRecord, 1);
		for (const auto& [host, mirror] : g_mirrors)
		{
			const UInt32 wanted = mirror.wanted ? 1 : 0;
			g_serialization->WriteRecordData(&host, sizeof(host));
			g_serialization->WriteRecordData(&mirror.local, sizeof(mirror.local));
			g_serialization->WriteRecordData(&mirror.base, sizeof(mirror.base));
			g_serialization->WriteRecordData(&wanted, sizeof(wanted));
			WriteSpot(mirror.spot);
		}
	}

	void ForgetCamp()
	{
		g_campfires.clear();
		g_bedrolls.clear();
		g_strayBedrolls.clear();
		g_wantsBed.clear();
		g_mirrors.clear();
		g_playerBedrollsHeld = -1;  // a loaded save carries its own count: not a drop
		g_campChanged = true;
	}

	// One co-save record, if it is one of the camp's; false for any other.
	bool LoadCampRecord(UInt32 type, UInt32 length)
	{
		if (type == kCampfiresRecord)
		{
			constexpr UInt32 kEntry = sizeof(UInt32) + sizeof(double) + kSpotSize;
			for (UInt32 read = 0; read + kEntry <= length; read += kEntry)
			{
				Campfire fire;
				fire.ref = ReadRef();
				g_serialization->ReadRecordData(&fire.litAt, sizeof(fire.litAt));
				fire.spot = ReadSpot();
				if (fire.ref)
					g_campfires.push_back(fire);
			}
		}
		else if (type == kBedrollsRecord)
		{
			constexpr UInt32 kEntry = 3 * sizeof(UInt32) + kSpotSize;
			for (UInt32 read = 0; read + kEntry <= length; read += kEntry)
			{
				const UInt32 npc = ReadRef();
				Bedroll bedroll;
				bedroll.ref = ReadRef();
				bedroll.owner = ReadRef();
				bedroll.spot = ReadSpot();
				if (npc && bedroll.ref)
					g_bedrolls[npc] = bedroll;
				else if (bedroll.ref)
					g_strayBedrolls.push_back(bedroll);
			}
		}
		else if (type == kMirrorsRecord)
		{
			constexpr UInt32 kEntry = 4 * sizeof(UInt32) + kSpotSize;
			for (UInt32 read = 0; read + kEntry <= length; read += kEntry)
			{
				UInt32 host = 0, wanted = 0;
				Mirror mirror;
				g_serialization->ReadRecordData(&host, sizeof(host));  // the host's id: never remapped here
				mirror.local = ReadRef();
				g_serialization->ReadRecordData(&mirror.base, sizeof(mirror.base));
				g_serialization->ReadRecordData(&wanted, sizeof(wanted));
				mirror.wanted = wanted != 0;
				mirror.spot = ReadSpot();
				if (host)
					g_mirrors[host] = mirror;
			}
		}
		else
			return false;
		g_campChanged = true;
		return true;
	}

	// --- Keeping followers following ----------------------------------------------------------
	// AddScriptPackage is easily lost: after a fight, when the game re-evaluates their AI, when a quest
	// script gives them its own package. They then wander off on their own business while the companion
	// still counts them as following. So who was told to follow (or stay) is remembered with that package,
	// checked every few seconds and given it back; the list is kept in the save (NVSE co-save), so each
	// save knows its own followers.
	constexpr ULONGLONG kFollowCheckMs = 3000;
	constexpr UInt32 kFollowPlayerPackageId = 0x00119230;
	constexpr UInt32 kStayHerePackageId = 0x00129114;
	constexpr UInt32 kFollowersRecord = 'FOLW';
	std::unordered_map<UInt32, UInt32> g_escorted;  // ref ID -> the package they should be running
	std::unordered_map<UInt32, int> g_offPackage;   // checks in a row they ran something else
	constexpr int kOffChecksBeforeFix = 2;          // a door or a word in passing takes a moment: not lost yet
	ULONGLONG g_followCheckedAt = 0;

	// --- Leading the player somewhere ----------------------------------------------------------
	// An escort package walks the NPC to a place and waits whenever the player falls behind. The game has
	// none for "any place", so each leader gets a copy of a plain vanilla one (no conditions, no scripts)
	// aimed at where they lead. The copy lives only in memory: a save keeps a leader as a follower.
	constexpr UInt32 kEscortTemplateId = 0x001384A8;  // vNiptonLegionCaravanTravel03, FalloutNV.esm
	constexpr float kArrivedDistance = 450.0f;        // ~6 m from the door or marker: "here we are"
	struct Lead
	{
		UInt32 place = 0;     // the door, map marker or person they lead to
		std::string name;     // as the companion named it
	};
	std::unordered_map<UInt32, Lead> g_leading;             // NPC ref ID -> where they lead
	std::unordered_map<UInt32, TESPackage*> g_leadPackages;  // NPC ref ID -> their own escort package

	bool IsLeadPackage(UInt32 package)
	{
		for (const auto& [ref, own] : g_leadPackages)
		{
			if (own && own->refID == package)
				return true;
		}
		return false;
	}

	void Escort(UInt32 refId, UInt32 package)
	{
		if (!IsLeadPackage(package))
			g_leading.erase(refId);  // following, staying or let go: not leading any more
		if (package)
			g_escorted[refId] = package;
		else
			g_escorted.erase(refId);
	}

	// `npc`'s escort package, aimed at `place`; null if the template is missing (another game version?).
	TESPackage* LeadPackage(UInt32 npc, TESObjectREFR* place)
	{
		TESPackage*& own = g_leadPackages[npc];
		if (!own)
		{
			auto* model = static_cast<TESPackage*>(LookupFormByID(kEscortTemplateId));
			if (!model || model->typeID != kFormType_TESPackage)
			{
				_WARNING("lead: escort package template %08X not found", kEscortTemplateId);
				g_leadPackages.erase(npc);
				return nullptr;
			}
			own = static_cast<TESPackage*>(model->CloneForm(false));
			if (!own)
			{
				g_leadPackages.erase(npc);
				return nullptr;
			}
			for (TESPackage::PackageAction* action : {&own->onBeginAction, &own->onEndAction, &own->onChangeAction})
				*action = {};
			_MESSAGE("lead: escort package %08X made for %08X", own->refID, npc);
		}
		// Fresh data, never the template's: the copy may share its pointers.
		auto* location = TESPackage::LocationData::Create();
		location->locationType = TESPackage::LocationData::kPackLocation_NearReference;
		location->radius = 128;
		location->object.refr = place;
		own->location = location;
		own->target = nullptr;
		own->SetTarget(PlayerCharacter::GetSingleton());
		return own;
	}

	const char* PackageName(UInt32 package)
	{
		return package == kFollowPlayerPackageId ? "follow" : package == kSleepPackageId ? "sleep"
			: IsLeadPackage(package) ? "lead" : "stay";
	}

	// A leader who got there: back to following the player, and the companion is told.
	void CheckArrivals()
	{
		for (auto it = g_leading.begin(); it != g_leading.end();)
		{
			const UInt32 npcRef = it->first;
			TESObjectREFR* npc = fnvai::LivingActor(npcRef);
			TESObjectREFR* place = fnvai::PlaceRef(it->second.place);
			if (!place)
				place = fnvai::LivingActor(it->second.place);
			const bool sameSpace = npc && place && npc->parentCell && place->parentCell
				&& (npc->parentCell == place->parentCell
					|| (npc->parentCell->worldSpace && npc->parentCell->worldSpace == place->parentCell->worldSpace));
			if (!sameSpace || GetDistance3D(npc, place) > kArrivedDistance)
			{
				++it;
				continue;
			}
			const std::string name = it->second.name;
			it = g_leading.erase(it);
			_MESSAGE("%08X led the player to %s", npcRef, name.c_str());
			Escort(npcRef, kFollowPlayerPackageId);
			Run((std::string("AddScriptPackage ") + kFollowPlayerPackage).c_str(), npc);
			g_bridge.Send({{"type", "lead_done"}, {"ref_id", npcRef}, {"place", name}});
		}
	}

	void KeepFollowersFollowing()
	{
		const ULONGLONG now = GetTickCount64();
		if (now - g_followCheckedAt < kFollowCheckMs || g_escorted.empty())
			return;
		g_followCheckedAt = now;
		if (InterfaceManager::IsMenuVisible(kMenuType_Dialog))
			return;  // talking through the game's dialogue runs a package of its own
		// Behind a loading screen a follower is being carried through the door with the player, on a package
		// of the game's own: handing them ours there fought it (Sunny into Freeside: loading stood for a minute).
		if (InterfaceManager::IsMenuVisible(kMenuType_Loading))
			return;
		CheckArrivals();
		for (auto it = g_escorted.begin(); it != g_escorted.end();)
		{
			TESForm* form = LookupFormByID(it->first);
			if (!form || (form->typeID != kFormType_Character && form->typeID != kFormType_Creature))
			{
				++it;  // not in the game right now (another plugin's actor not loaded?): keep them listed
				continue;
			}
			auto* actor = static_cast<Actor*>(form);
			if (!fnvai::LivingActor(it->first))
			{
				// Down, not necessarily gone: an essential NPC knocked out gets back up still running our
				// package, and dropping them here left them following with nobody knowing it.
				++it;
				continue;
			}
			if (!actor->parentCell || !actor->baseProcess || fnvai::InCombat(actor))
			{
				++it;  // left behind in another cell, or fighting: the game's business for now
				continue;
			}
			if (*(reinterpret_cast<const UInt8*>(actor) + kTeammateFlag))
			{
				// The player's teammate: hired through the game's own companion system or a mod
				// (SunnySmilesCompanion.esp), whose follow, wait and door packages lead them now. Ours on top
				// of those took turns with them (91000AE5, FF001FEA in the log); theirs is following too.
				g_offPackage.erase(it->first);
				++it;
				continue;
			}
			TESPackage* running = actor->baseProcess->GetCurrentPackage();
			if (running && running->refID == it->second)
			{
				g_offPackage.erase(it->first);
				++it;
				continue;
			}
			if (++g_offPackage[it->first] >= kOffChecksBeforeFix)
			{
				g_offPackage.erase(it->first);
				char line[48];
				sprintf_s(line, "AddScriptPackage %08X", it->second);
				_MESSAGE("%08X dropped their %s package (running %08X now): given it back", it->first,
					PackageName(it->second), running ? running->refID : 0);
				Run(line, actor);
			}
			++it;
		}
	}

	// Someone seen running our follow package who isn't listed (a save from before the list was kept, a
	// co-save that didn't come along, a mod that hired them): ours to keep following from now on, or the
	// first package another mod hands them takes them away for good.
	void AdoptFollowers(const fnvai::json& actors)
	{
		for (const fnvai::json& actor : actors)
		{
			if (!actor.is_object() || !actor.value("follows_player", false))
				continue;
			const UInt32 refId = actor.value("ref_id", 0u);
			if (refId && !g_escorted.count(refId))
			{
				_MESSAGE("%08X follows the player without being listed: kept following from now on", refId);
				Escort(refId, kFollowPlayerPackageId);
			}
		}
	}

	void SaveFollowers(void*)
	{
		g_serialization->OpenRecord(kFollowersRecord, 1);
		for (const auto& [refId, held] : g_escorted)
		{
			// A leader's own package is gone after loading: the save has them follow instead.
			const UInt32 package = IsLeadPackage(held) ? kFollowPlayerPackageId : held;
			g_serialization->WriteRecordData(&refId, sizeof(refId));
			g_serialization->WriteRecordData(&package, sizeof(package));
		}
		SaveCamp();
	}

	void LoadFollowers(void*)
	{
		g_escorted.clear();
		g_leading.clear();
		ForgetCamp();
		UInt32 type = 0, version = 0, length = 0;
		while (g_serialization->GetNextRecordInfo(&type, &version, &length))
		{
			if (LoadCampRecord(type, length))
				continue;
			if (type != kFollowersRecord)
				continue;
			for (UInt32 read = 0; read + 8 <= length; read += 8)
			{
				UInt32 refId = 0, package = 0, resolved = 0;
				g_serialization->ReadRecordData(&refId, sizeof(refId));
				g_serialization->ReadRecordData(&package, sizeof(package));
				if (g_serialization->ResolveRefID(refId, &resolved))  // load order may have changed
					g_escorted[resolved] = package;
			}
		}
		g_followCheckedAt = 0;
	}

	void NewGameNoFollowers(void*)
	{
		g_escorted.clear();
		g_leading.clear();
		ForgetCamp();
	}

	// The package the plugin keeps `refId` on, as the companion names it; null for nobody.
	const char* EscortOf(UInt32 refId)
	{
		const auto it = g_escorted.find(refId);
		if (it == g_escorted.end())
			return nullptr;
		const char* name = PackageName(it->second);
		return std::string_view(name) == "lead" ? "follow" : name;  // leading is travelling with the player too
	}

	fnvai::json EscortedList()
	{
		fnvai::json list = fnvai::json::array();
		for (const auto& [refId, package] : g_escorted)
			list.push_back({{"ref_id", refId}, {"stay", package == kStayHerePackageId || package == kSleepPackageId},
				{"sleep", package == kSleepPackageId}});
		return list;
	}
	constexpr int kMaxCaps = 5000;      // per action: a model can't drain or flood the player's wallet
	constexpr int kMaxItemCount = 20;   // per action

	bool Run(const char* line, TESObjectREFR* subject)
	{
		bool ok = g_console && g_console->RunScriptLine2(line, subject, true);
		if (!ok && g_console && subject)
		{
			// Run on the reference it failed once for every line in a whole session (Look, PlayIdle,
			// AddScriptPackage on Sunny alike): the console's own form, "00104E85.Look player", instead.
			char explicitLine[160];
			sprintf_s(explicitLine, "%08X.%s", subject->refID, line);
			ok = g_console->RunScriptLine2(explicitLine, nullptr, true);
			_MESSAGE("action line '%s' on %08X: FAILED; as '%s': %s", line, subject->refID, explicitLine,
				ok ? "ok" : "FAILED");
			return ok;
		}
		_MESSAGE("action line '%s' on %08X: %s", line, subject ? subject->refID : 0, ok ? "ok" : "FAILED");
		return ok;
	}

	// Plays an idle animation. Vanilla PlayIdle checks the idle's own conditions (a bottle in hand, a
	// chair...) and quietly does nothing when they fail; JIP LN's PlayIdleEx plays it outright. Without
	// JIP the first attempt fails to compile, and PlayIdle is used from then on.
	bool g_playIdleEx = true;

	bool PlayIdle(TESObjectREFR* actor, const char* idleFormId)
	{
		char line[48];
		if (g_playIdleEx)
		{
			sprintf_s(line, "PlayIdleEx %s", idleFormId);
			if (Run(line, actor))
				return true;
			g_playIdleEx = false;
			_MESSAGE("PlayIdleEx unavailable (JIP LN NVSE not installed?): idles may not play");
		}
		sprintf_s(line, "PlayIdle %s", idleFormId);
		return Run(line, actor);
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

	// --- One-on-one fights ---------------------------------------------------------------------
	// StartCombat makes everyone around whose Assistance says "help allies" join in, so one angry
	// villager brings the whole town down on the player. For a fight the speaker picks, the others
	// nearby (not the player's companions) get Assistance 0, and their own value back once it's over.
	// The originals are also written to FNVAI_bystanders.txt, so a save made mid-fight is mended on load.
	constexpr ULONGLONG kFightGraceMs = 5000;  // StartCombat takes a moment to show up in IsInCombat
	constexpr ULONGLONG kFightCheckMs = 1000;

	std::unordered_map<UInt32, int> g_bystanders;  // ref ID -> Assistance before the fight
	std::vector<UInt32> g_duelists;                // NPCs fighting the player on their own
	ULONGLONG g_duelStarted = 0;
	ULONGLONG g_duelCheckedAt = 0;

	void SaveBystanders()
	{
		std::ofstream file(g_bystanderFile, std::ios::trunc);
		for (const auto& [refId, assistance] : g_bystanders)
			file << std::hex << refId << ' ' << std::dec << assistance << '\n';
	}

	void LoadBystanders()
	{
		std::ifstream file(g_bystanderFile);
		UInt32 refId = 0;
		int assistance = 0;
		while (file >> std::hex >> refId >> std::dec >> assistance)
			g_bystanders.try_emplace(refId, assistance);
	}

	// Gives everyone their Assistance back. Actors not loaded right now keep their entry for next time.
	void ReleaseBystanders()
	{
		for (auto it = g_bystanders.begin(); it != g_bystanders.end();)
		{
			TESForm* form = LookupFormByID(it->first);
			if (!form || (form->typeID != kFormType_Character && form->typeID != kFormType_Creature))
			{
				++it;
				continue;
			}
			char line[48];
			sprintf_s(line, "SetAV Assistance %d", it->second);
			Run(line, static_cast<TESObjectREFR*>(form));
			it = g_bystanders.erase(it);
		}
		g_duelists.clear();
		SaveBystanders();
	}

	// `target`: whom they fight, the player unless a co-op friend's stand-in; bystanders are those around
	// `center` (the player, or the NPC when it's a friend's fight run in the host's game).
	bool StartDuel(TESObjectREFR* npc, TESObjectREFR* target = nullptr, TESObjectREFR* center = nullptr)
	{
		for (TESObjectREFR* actor : fnvai::ActorsAround(g_scanRadius, center))
		{
			if (actor == npc || fnvai::IsPlayerTeammate(actor) || fnvai::InCombat(actor))
				continue;  // already fighting: an earlier duel, or a fight of their own
			const int assistance = fnvai::ActorValue(actor, eActorVal_Assistance);
			if (assistance <= 0 || !g_bystanders.try_emplace(actor->refID, assistance).second)
				continue;
			Run("SetAV Assistance 0", actor);
		}
		SaveBystanders();
		if (std::find(g_duelists.begin(), g_duelists.end(), npc->refID) == g_duelists.end())
			g_duelists.push_back(npc->refID);
		g_duelStarted = GetTickCount64();
		if (!target)
			return Run("StartCombat player", npc);
		char line[48];
		sprintf_s(line, "StartCombat %08X", target->refID);
		return Run(line, npc);
	}

	// The fight is over once every duelist is dead, gone, or out of combat.
	void UpdateDuels()
	{
		const ULONGLONG now = GetTickCount64();
		if (g_duelists.empty() || now - g_duelStarted < kFightGraceMs || now - g_duelCheckedAt < kFightCheckMs)
			return;
		g_duelCheckedAt = now;
		for (UInt32 refId : g_duelists)
		{
			TESObjectREFR* npc = fnvai::LivingActor(refId);
			if (npc && fnvai::InCombat(npc))
				return;
		}
		_MESSAGE("duel over: %u bystanders get their Assistance back", static_cast<UInt32>(g_bystanders.size()));
		ReleaseBystanders();
	}

	// Every action the companion sent gets exactly one result, in order, so it can tell the NPC
	// what actually happened.
	// `count`: how many items or caps actually changed hands, for a half of a co-op deal (below).
	bool ReportAction(const fnvai::json& message, bool ok, const char* reason = "", int count = -1)
	{
		fnvai::json result = {
			{"type", "action_result"},
			{"ref_id", message.value("ref_id", 0u)},
			{"action", message.value("action", "")},
			{"ok", ok},
			{"reason", reason},
		};
		if (message.contains("step_id"))
			result["step_id"] = message["step_id"];  // co-op: the companion waits for this very step
		if (count >= 0)
			result["count"] = count;
		g_bridge.Send(std::move(result));
		return ok;
	}

	// --- Bedrolls ------------------------------------------------------------------------------
	// Told to sleep, a companion looks for a bed within reach (the sleep package). Out in the wasteland
	// there is none, and they would just stand there: when they haven't started for a bed a little while
	// later, they roll out a bedroll at their feet and lie down on it. It is rolled up again (removed) as
	// soon as they are off the sleep package: woken and told to come along, wait, or go their own way.
	constexpr ULONGLONG kBedWaitMs = 10000;
	constexpr ULONGLONG kBedrollCheckMs = 1000;
	ULONGLONG g_bedrollsCheckedAt = 0;

	// The bedroll item back to whoever it was taken from (the NPC, or the player if it was theirs or the
	// NPC is gone), when it is rolled up.
	void GiveBedrollBack(const Bedroll& bedroll)
	{
		TESForm* item = bedroll.owner ? BedrollItem() : nullptr;
		if (!item)
			return;
		TESObjectREFR* player = PlayerCharacter::GetSingleton();
		TESObjectREFR* owner = bedroll.owner == kPlayerRef ? player : fnvai::LivingActor(bedroll.owner);
		if (!owner)
			owner = player;
		char line[48];
		sprintf_s(line, "AddItem %08X 1 1", item->refID);
		if (owner)
			Run(line, owner);
	}

	void RollUpBedroll(UInt32 npc, const Bedroll& bedroll)
	{
		GiveBedrollBack(bedroll);
		if (!TakeAway(bedroll.ref, kBedrollBaseId))
			g_strayBedrolls.push_back({bedroll.ref, 0, bedroll.spot});  // the item is back already
		g_campChanged = true;
		_MESSAGE("%08X rolled up their bedroll", npc);
	}

	void RollOutBedroll(TESObjectREFR* npc)
	{
		const auto had = g_bedrolls.find(npc->refID);
		if (had != g_bedrolls.end())
		{
			if (TESObjectREFR* old = PlacedRef(had->second.ref, kBedrollBaseId); old && SameSpace(npc, old)
				&& GetDistance3D(npc, old) < 200.0f)
				return;  // theirs lies right here already
			RollUpBedroll(had->first, had->second);
			g_bedrolls.erase(had);
		}
		// With FNVAI_Camping.esp a bedroll is something made and carried: their own, or else the player's.
		UInt32 owner = 0;
		TESForm* item = BedrollItem();
		if (item)
		{
			TESObjectREFR* player = PlayerCharacter::GetSingleton();
			if (fnvai::ItemCount(npc, item->refID) > 0)
				owner = npc->refID;
			else if (player && fnvai::ItemCount(player, item->refID) > 0)
				owner = kPlayerRef;
			if (!owner)
			{
				// Nothing to sleep on: they sit down where they are and rest instead.
				_MESSAGE("%08X found no bed and has no bedroll: rests sitting instead", npc->refID);
				Escort(npc->refID, kStayHerePackageId);
				Run((std::string("AddScriptPackage ") + kStayHerePackage).c_str(), npc);
				Run("EvaluatePackage", npc);
				g_bridge.Send({{"type", "no_bedroll"}, {"ref_id", npc->refID}});
				return;
			}
		}
		TESObjectREFR* bedroll = PlaceBy(npc, kBedrollBaseId, kFormType_TESFurniture, true);
		if (!bedroll)
		{
			_WARNING("%08X couldn't roll out a bedroll", npc->refID);
			return;
		}
		if (owner)
		{
			char line[48];
			sprintf_s(line, "RemoveItem %08X 1 1", item->refID);
			Run(line, owner == kPlayerRef ? PlayerCharacter::GetSingleton() : npc);
		}
		g_bedrolls[npc->refID] = {bedroll->refID, owner, SpotOf(bedroll)};
		g_campChanged = true;
		_MESSAGE("%08X found no bed: rolled out bedroll %08X", npc->refID, bedroll->refID);
		Run("EvaluatePackage", npc);
		g_bridge.Send({{"type", "bedroll_laid"}, {"ref_id", npc->refID}, {"players", owner == kPlayerRef}});
	}

	// The player's own bedroll (FNVAI_Camping.esp): dropped from the inventory, it is rolled out right
	// there, to sleep on like any bed (activate it). Once the player has gone on, it is rolled up and back
	// in their inventory.
	constexpr float kPlayerBedrollReach = 2000.0f;  // ~28 m
	constexpr float kDroppedNear = 600.0f;
	constexpr ULONGLONG kPlayerBedrollCheckMs = 500;
	ULONGLONG g_playerBedrollCheckedAt = 0;

	void LayPlayerBedroll(PlayerCharacter* player, TESObjectREFR* dropped, TESForm* item)
	{
		const auto had = g_bedrolls.find(kPlayerRef);
		if (had != g_bedrolls.end())
		{
			RollUpBedroll(kPlayerRef, had->second);  // one at a time: the old one comes back first
			g_bedrolls.erase(had);
		}
		TESObjectREFR* bedroll = PlaceBy(player, kBedrollBaseId, kFormType_TESFurniture, true);
		if (!bedroll)
			return;  // the dropped one stays on the ground, to pick up
		TakeAway(dropped->refID, item->refID);
		g_bedrolls[kPlayerRef] = {bedroll->refID, kPlayerRef, SpotOf(bedroll)};
		g_campChanged = true;
		_MESSAGE("the player rolled out their bedroll %08X", bedroll->refID);
	}

	void WatchPlayerBedroll()
	{
		const ULONGLONG now = GetTickCount64();
		if (now - g_playerBedrollCheckedAt < kPlayerBedrollCheckMs)
			return;
		g_playerBedrollCheckedAt = now;
		TESForm* item = BedrollItem();
		PlayerCharacter* player = PlayerCharacter::GetSingleton();
		if (!item || !player || !player->parentCell)
			return;
		const int held = fnvai::ItemCount(player, item->refID);
		const bool fewer = g_playerBedrollsHeld >= 0 && held < g_playerBedrollsHeld;
		g_playerBedrollsHeld = held;
		// Fewer with no container or trade screen open: dropped (handed over is not dropped).
		if (fewer && !InterfaceManager::IsMenuVisible(kMenuType_Container)
			&& !InterfaceManager::IsMenuVisible(kMenuType_Barter))
		{
			if (TESObjectREFR* dropped = fnvai::NearestOfBase(item->refID, kDroppedNear))
				LayPlayerBedroll(player, dropped, item);
		}
		const auto laid = g_bedrolls.find(kPlayerRef);
		if (laid != g_bedrolls.end() && DistanceTo(player, laid->second.spot) > kPlayerBedrollReach)
		{
			RollUpBedroll(kPlayerRef, laid->second);
			g_bedrolls.erase(laid);
			g_playerBedrollsHeld = -1;  // the one given back is not a new drop either way
		}
	}

	void TendBedrolls()
	{
		WatchPlayerBedroll();
		const ULONGLONG now = GetTickCount64();
		if ((g_wantsBed.empty() && g_bedrolls.empty() && g_strayBedrolls.empty())
			|| now - g_bedrollsCheckedAt < kBedrollCheckMs)
			return;
		g_bedrollsCheckedAt = now;
		auto sleeping = [](UInt32 npc) {
			const auto it = g_escorted.find(npc);
			return it != g_escorted.end() && it->second == kSleepPackageId;
		};
		for (auto it = g_wantsBed.begin(); it != g_wantsBed.end();)
		{
			TESObjectREFR* npc = fnvai::LivingActor(it->first);
			const int state = npc ? fnvai::SleepState(npc) : -1;
			if (!npc || !sleeping(it->first) || state == 2 || state == 3)
				it = g_wantsBed.erase(it);  // gone, told otherwise, or found a bed
			else if (now - it->second >= kBedWaitMs)
			{
				RollOutBedroll(npc);
				it = g_wantsBed.erase(it);
			}
			else
				++it;
		}
		for (auto it = g_bedrolls.begin(); it != g_bedrolls.end();)
		{
			if (it->first == kPlayerRef || (sleeping(it->first) && fnvai::LivingActor(it->first)))
			{
				++it;
				continue;
			}
			RollUpBedroll(it->first, it->second);
			it = g_bedrolls.erase(it);
		}
		const size_t strays = g_strayBedrolls.size();
		g_strayBedrolls.erase(std::remove_if(g_strayBedrolls.begin(), g_strayBedrolls.end(),
			[](const Bedroll& stray) { return TakeAway(stray.ref, kBedrollBaseId); }), g_strayBedrolls.end());
		if (g_strayBedrolls.size() != strays)
			g_campChanged = true;
	}

	// --- Waking sleepers ------------------------------------------------------------------------
	// Spoken to in bed, an NPC gets up: the no-sleep sandbox package (the one "stay" uses) has them stand
	// where they are. Some time after the last line they said, it is taken away and they go back to their
	// own routine, bed included. Followers and those told to wait keep their own package.
	constexpr ULONGLONG kAwakeMs = 120000;
	std::unordered_map<UInt32, ULONGLONG> g_woken;  // ref ID -> when they last spoke
	ULONGLONG g_wokenCheckedAt = 0;

	void Wake(UInt32 refId)
	{
		TESObjectREFR* npc = fnvai::LivingActor(refId);
		if (!npc)
			return;
		if (!g_woken.count(refId) && !g_escorted.count(refId))
		{
			Run((std::string("AddScriptPackage ") + kStayHerePackage).c_str(), npc);
			Run("EvaluatePackage", npc);
			_MESSAGE("%08X woken up", refId);
		}
		g_woken[refId] = GetTickCount64();
	}

	void KeepAwake(UInt32 refId)
	{
		auto it = g_woken.find(refId);
		if (it != g_woken.end())
			it->second = GetTickCount64();
	}

	void LetSleepersSleep()
	{
		const ULONGLONG now = GetTickCount64();
		if (g_woken.empty() || now - g_wokenCheckedAt < kFollowCheckMs)
			return;
		g_wokenCheckedAt = now;
		for (auto it = g_woken.begin(); it != g_woken.end();)
		{
			if (now - it->second < kAwakeMs)
			{
				++it;
				continue;
			}
			TESObjectREFR* npc = fnvai::LivingActor(it->first);
			if (npc && !g_escorted.count(it->first))  // asked to follow or stay meanwhile: theirs now
			{
				Run("RemoveScriptPackage", npc);
				Run("EvaluatePackage", npc);
				_MESSAGE("%08X back to their routine", it->first);
			}
			it = g_woken.erase(it);
		}
	}

	// --- Halves of a deal in co-op ------------------------------------------------------------------
	// In a friend's co-op game the NPC lives in the host's game (its inventory too), while the friend's pack
	// is in the friend's own. The companion splits a handover into the NPC's half, run in the host's game,
	// and the player's half, run in the friend's, one after the other; each reports how much went through
	// ("count") so the other half moves exactly that. Caps travel as "caps": true with "amount".
	//
	//   npc_hand     the NPC gives: "stash" = all of `count` (what they carry, the rest from the stash the
	//                lore gives them), else only what they carry; none is `lacking` (the reason given)
	//   npc_get      the NPC receives; armour or a weapon is put on, as with a gift ("equip")
	//   player_hand  the player gives from the pack: never a key, a quest item or what they wear
	//   player_get   the player receives ("silent": no "added" message)
	//   player_eat   the player eats or drinks one: poured for them ("give") or from their pack
	bool RunHalf(const fnvai::json& message, const std::string& action, TESObjectREFR* npc,
		TESObjectREFR* player, TESForm* item, int count, int amount)
	{
		const bool caps = message.value("caps", false);
		if (!caps && !fnvai::IsInventoryItem(item))
			return ReportAction(message, false, "no_such_item");
		const UInt32 formId = caps ? kCaps : item->refID;
		const int wanted = caps ? amount : count;
		if (wanted <= 0)
			return ReportAction(message, false, "failed");
		char line[64];
		if (action == "npc_hand")
		{
			const int carried = (std::min)(wanted, fnvai::ItemCount(npc, formId));
			const int given = message.value("stash", false) && !caps ? wanted : carried;
			if (given <= 0)
				return ReportAction(message, false, message.value("lacking", std::string("failed")).c_str());
			if (carried > 0)
			{
				sprintf_s(line, "RemoveItem %08X %d", formId, carried);
				if (!Run(line, npc))
					return ReportAction(message, false, "failed");
			}
			return ReportAction(message, true, "", given);
		}
		if (action == "npc_get")
		{
			sprintf_s(line, "AddItem %08X %d", formId, wanted);
			if (!Run(line, npc))
				return ReportAction(message, false, "failed");
			if (!caps && message.value("equip", false)
				&& (item->typeID == kFormType_TESObjectARMO || item->typeID == kFormType_TESObjectWEAP))
			{
				sprintf_s(line, "EquipItem %08X", formId);
				Run(line, npc);
			}
			return ReportAction(message, true, "", wanted);
		}
		if (action == "player_get")
		{
			sprintf_s(line, message.value("silent", false) ? "AddItem %08X %d 1" : "AddItem %08X %d", formId, wanted);
			return ReportAction(message, Run(line, player), "", wanted);
		}
		if (action == "player_hand")
		{
			if (caps)
			{
				if (fnvai::ItemCount(player, kCaps) < wanted)
					return ReportAction(message, false, "player_lacks_caps");
				sprintf_s(line, "RemoveItem %08X %d", kCaps, wanted);
				return ReportAction(message, Run(line, player), "", wanted);
			}
			if (item->typeID == kFormType_TESKey || item->IsQuestItem())
				return ReportAction(message, false, "no_such_item");
			const int worn = fnvai::WornCount(player, item);
			const int handed = (std::min)(wanted, fnvai::ItemCount(player, formId) - worn);
			if (handed <= 0)
				return ReportAction(message, false, worn ? "player_wears_item" : "player_lacks_item");
			sprintf_s(line, "RemoveItem %08X %d", formId, handed);
			if (!Run(line, player))
				return ReportAction(message, false, "failed");
			if (worn && fnvai::WornCount(player, item) < worn)
			{
				sprintf_s(line, "EquipItem %08X 0 1", formId);  // RemoveItem may take the worn copy first
				Run(line, player);
			}
			return ReportAction(message, true, "", handed);
		}
		// player_eat
		if (caps || item->typeID != kFormType_AlchemyItem)
			return ReportAction(message, false, "no_such_item");
		if (message.value("give", false))
		{
			sprintf_s(line, message.value("silent", false) ? "AddItem %08X 1 1" : "AddItem %08X 1", formId);
			Run(line, player);
		}
		else if (fnvai::ItemCount(player, formId) < 1)
			return ReportAction(message, false, "npc_lacks_item");
		sprintf_s(line, "EquipItem %08X", formId);
		return ReportAction(message, Run(line, player), "", 1);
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
		// Co-op, in the host's game for a friend: the scene is around the NPC (the friend may be far from the
		// host), and "the player" in a fight or a truce is the friend's stand-in here.
		TESObjectREFR* center = message.value("around_npc", false) ? npc : nullptr;
		TESObjectREFR* friendHere = nullptr;
		if (message.contains("target_player"))
		{
			const UInt32 standIn = fnvai::coop::PlayerRefOf(message.value("target_player", 0u) & 0xFF);
			friendHere = standIn ? fnvai::LivingActor(standIn) : nullptr;
			if (!friendHere && (action == "attack" || action == "make_peace"))
				return ReportAction(message, false, "player_not_here");
		}
		const int amount = (std::max)(0, (std::min)(message.value("amount", 0), kMaxCaps));
		const int count = (std::max)(1, (std::min)(message.value("count", 1), kMaxItemCount));
		TESForm* item = fnvai::FormByKey(message.value("item", fnvai::json()));
		const bool needsItem = action == "sell" || action == "give_item" || action == "take_item"
			|| action == "return_item";
		if (needsItem && !fnvai::IsInventoryItem(item))
		{
			_WARNING("action %s: item is not an inventory object", action.c_str());
			return ReportAction(message, false, "no_such_item");
		}
		if (action == "consume" && (!item || item->typeID != kFormType_AlchemyItem))
		{
			_WARNING("action consume: item is not food or drink");
			return ReportAction(message, false, "no_such_item");
		}

		if (action == "follow")
		{
			Escort(npc->refID, kFollowPlayerPackageId);
			return ReportAction(message, Run((std::string("AddScriptPackage ") + kFollowPlayerPackage).c_str(), npc));
		}
		else if (action == "lead")
		{
			// Only to a place the plugin itself offered (a door, a map marker) or someone alive nearby.
			const UInt32 placeId = message.value("place_ref", 0u);
			TESObjectREFR* place = fnvai::PlaceRef(placeId);
			if (!place)
				place = fnvai::LivingActor(placeId);
			if (!place || place == npc)
				return ReportAction(message, false, "no_such_place");
			TESPackage* package = LeadPackage(npc->refID, place);
			if (!package)
				return ReportAction(message, false, "no_escort_package");
			Escort(npc->refID, package->refID);
			g_leading[npc->refID] = {place->refID, message.value("place", std::string())};
			char line[48];
			sprintf_s(line, "AddScriptPackage %08X", package->refID);
			Run(line, npc);
			return ReportAction(message, Run("EvaluatePackage", npc));
		}
		else if (action == "stay")
		{
			Escort(npc->refID, kStayHerePackageId);
			Run((std::string("AddScriptPackage ") + kStayHerePackage).c_str(), npc);
			return ReportAction(message, Run("EvaluatePackage", npc));
		}
		else if (action == "campfire")
		{
			// Lights a fire a step ahead and sits down by it: then waits there like "stay".
			const std::string why = LightCampfire(npc);
			if (!why.empty())
				return ReportAction(message, false, why.c_str());
			Escort(npc->refID, kStayHerePackageId);
			Run((std::string("AddScriptPackage ") + kStayHerePackage).c_str(), npc);
			return ReportAction(message, Run("EvaluatePackage", npc));
		}
		else if (action == "teach_bedroll")
		{
			// The recipe into the player's Pip-Boy: with it they can make a bedroll at a workbench.
			TESForm* note = BedrollNote();
			if (!note)
				return ReportAction(message, false, "no_camping_esp");
			if (PlayerHasNote(note))
				return ReportAction(message, false, "already_known");
			char line[48];
			sprintf_s(line, "AddNote %08X", note->refID);
			return ReportAction(message, Run(line, player));
		}
		else if (action == "rest_up")
		{
			// A night's sleep or a long rest: back to full health.
			return ReportAction(message, Run("ResetHealth", npc));
		}
		else if (action == "sleep")
		{
			// Lies down in the nearest free bed and sleeps until told otherwise (follow, stay, stop); kept
			// on it like a follower, or the next package their own AI picks gets them right back up. With no
			// bed in reach they roll out a bedroll a little later (TendBedrolls).
			Escort(npc->refID, kSleepPackageId);
			g_wantsBed[npc->refID] = GetTickCount64();
			Run((std::string("AddScriptPackage ") + kSleepPackage).c_str(), npc);
			return ReportAction(message, Run("EvaluatePackage", npc));
		}
		else if (action == "stop")
		{
			Escort(npc->refID, 0);
			Run("StopCombat", npc);
			Run("RemoveScriptPackage", npc);
			return ReportAction(message, Run("EvaluatePackage", npc));
		}
		else if (action == "make_peace")
		{
			// Everyone around who is fighting the player stands down, not just the speaker, and the
			// alarm about the player is cleared so the town doesn't pick the fight up again.
			std::vector<TESObjectREFR*> fighting = fnvai::ActorsInCombat(g_scanRadius, center);
			if (std::find(fighting.begin(), fighting.end(), npc) == fighting.end())
				fighting.push_back(npc);
			for (TESObjectREFR* actor : fighting)
				Run("StopCombat", actor);
			Run("StopCombatAlarmOnActor", friendHere ? friendHere : player);
			// Attacking or killing a faction member flags the whole faction against the player, and its
			// members pick the fight up again on sight. The truce settles that too. (SetPCEnemyofFaction
			// is left alone: quest scripts use it for story hostility, e.g. the Legion.)
			std::vector<TESFaction*> settled;
			for (TESObjectREFR* actor : fighting)
			{
				for (TESFaction* faction : fnvai::FactionsOf(actor))
				{
					if (std::find(settled.begin(), settled.end(), faction) != settled.end())
						continue;
					settled.push_back(faction);
					char line[64];
					if (fnvai::PlayerAttacked(faction))
					{
						sprintf_s(line, "SetPCFactionAttack %08X 0", faction->refID);
						Run(line, npc);
					}
					if (fnvai::PlayerMurdered(faction))
					{
						sprintf_s(line, "SetPCFactionMurder %08X 0", faction->refID);
						Run(line, npc);
					}
				}
			}
			ReleaseBystanders();
			_MESSAGE("make_peace: %u actors stood down", static_cast<UInt32>(fighting.size()));
			return ReportAction(message, true);
		}
		else if (action == "attack")
		{
			Escort(npc->refID, 0);  // turned on the player: no longer leads anywhere
			return ReportAction(message, StartDuel(npc, friendHere, center));
		}
		else if (action == "vouch" || action == "forgive" || action == "denounce")
		{
			// The NPC talks to their people: the player's fame or infamy with the NPC's reputation
			// (Goodsprings, NCR, ...) changes by 2 on the game's 1..5 scale, a modest step.
			TESReputation* reputation = fnvai::ReputationOf(npc);
			if (!reputation)
				return ReportAction(message, false, "no_reputation");
			const char* change = action == "vouch" ? "AddReputation %08X 1 2"          // fame
				: action == "forgive" ? "RemoveReputation %08X 0 2"                        // infamy
				: "AddReputation %08X 0 2";                                                // infamy
			char line[64];
			sprintf_s(line, change, reputation->refID);
			return ReportAction(message, Run(line, npc));
		}
		else if (action == "return_item")
		{
			// Back to the player: something they handed the NPC earlier. Only what the NPC really has.
			const int back = (std::min)(count, fnvai::ItemCount(npc, item->refID));
			if (back <= 0)
				return ReportAction(message, false, "npc_lacks_return");
			char line[64];
			sprintf_s(line, "RemoveItem %08X %d", item->refID, back);
			if (!Run(line, npc))
				return ReportAction(message, false, "failed");
			sprintf_s(line, "AddItem %08X %d", item->refID, back);
			return ReportAction(message, Run(line, player));
		}
		else if (action == "share")
		{
			// The NPC opens their pack to the player: the player decides what to hand over (or take back).
			g_shareBefore = fnvai::CarriedCounts(player);
			g_shareWith = npc->refID;
			g_shareAskedAt = GetTickCount64();
			g_shareOpen = false;
			g_shareTriedTeammate = false;
			g_shareMadeTeammate = false;
			return ReportAction(message, Run("OpenTeammateContainer", npc));
		}
		else if (action == "trade")
		{
			g_barterMerchant = npc->refID;  // so the barter watcher knows who the player traded with
			return ReportAction(message, Run("ShowBarterMenu", npc));
		}
		else if (action == "give_caps")
		{
			// Only what they carry: "count" says how much that was, as it may be less than promised.
			const int given = (std::min)(amount, fnvai::ItemCount(npc, kCaps));
			if (given <= 0)
				return ReportAction(message, false, "npc_has_no_caps");
			return ReportAction(message, MoveCaps(npc, player, given), "", given);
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
		else if (action == "take_item")
		{
			// The player hands the NPC something they carry: a gift, or what the NPC just paid for.
			// Never a key or a quest item, and no more than the player has.
			if (item->typeID == kFormType_TESKey || item->IsQuestItem())
				return ReportAction(message, false, "no_such_item");
			// Never what the player has on: only spare copies from the pack.
			const int worn = fnvai::WornCount(player, item);
			const int spare = fnvai::ItemCount(player, item->refID) - worn;
			const int handed = (std::min)(count, spare);
			if (handed <= 0)
				return ReportAction(message, false, worn ? "player_wears_item" : "player_lacks_item");
			char line[64];
			sprintf_s(line, "RemoveItem %08X %d", item->refID, handed);
			if (!Run(line, player))
				return ReportAction(message, false, "failed");
			if (worn && fnvai::WornCount(player, item) < worn)
			{
				// RemoveItem may take the worn copy first: put a spare one back on, silently.
				sprintf_s(line, "EquipItem %08X 0 1", item->refID);
				Run(line, player);
			}
			sprintf_s(line, "AddItem %08X %d", item->refID, handed);
			if (!Run(line, npc))
				return ReportAction(message, false, "failed");
			// Armour handed over is put on and a weapon taken in hand, as people do with what they're
			// given to protect themselves; left in the pack, the gift would change nothing.
			if (item->typeID == kFormType_TESObjectARMO || item->typeID == kFormType_TESObjectWEAP)
			{
				sprintf_s(line, "EquipItem %08X", item->refID);
				Run(line, npc);
			}
			return ReportAction(message, true);
		}
		else if (action == "consume")
		{
			// Someone here eats or drinks: the player, or an actor near them. With "give" it is poured
			// for them first (a round for the saloon); otherwise it comes from what they carry (food the
			// player just handed them). It is used up with its usual effects, and an NPC who stands or
			// sits free also lifts the glass or takes a bite.
			const UInt32 target = message.value("target", npc->refID);
			TESObjectREFR* eater = target == kPlayerRef ? player : fnvai::LivingActor(target);
			const std::vector<TESObjectREFR*> around = fnvai::ActorsAround(g_scanRadius, center);
			if (!eater || (eater != player && eater != npc && std::find(around.begin(), around.end(), eater) == around.end()))
				return ReportAction(message, false, "npc_gone");
			char line[64];
			if (message.value("from_npc", false))
			{
				// A companion patches someone up from their own pack (a stimpak, RadAway, water): the player,
				// themselves, or another of the party, a dog included.
				if (fnvai::ItemCount(npc, item->refID) < 1)
					return ReportAction(message, false, "npc_lacks_item");
				sprintf_s(line, "RemoveItem %08X 1", item->refID);
				if (!Run(line, npc))
					return ReportAction(message, false, "failed");
				if (eater != player)
				{
					// Creatures don't eat from an inventory: the item's effects are cast on them instead.
					sprintf_s(line, "CastImmediateOnSelf %08X", item->refID);
					return ReportAction(message, Run(line, eater));
				}
				sprintf_s(line, "AddItem %08X 1 1", item->refID);  // silently: no "added" message
				Run(line, eater);
			}
			else if (message.value("give", false))
			{
				sprintf_s(line, "AddItem %08X 1", item->refID);
				Run(line, eater);
			}
			else if (fnvai::ItemCount(eater, item->refID) < 1)
				return ReportAction(message, false, "npc_lacks_item");
			sprintf_s(line, "EquipItem %08X", item->refID);  // eating or drinking it: it is used up
			const bool ok = Run(line, eater);
			if (ok && eater != player && fnvai::CanGesture(eater))
				PlayIdle(eater, message.value("idle", "drink") == "eat" ? kEatIdle : kDrinkIdle);
			return ReportAction(message, ok);
		}
		else if (action == "npc_hand" || action == "npc_get" || action == "player_hand" || action == "player_get"
			|| action == "player_eat")
		{
			return RunHalf(message, action, npc, player, item, count, amount);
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

	// A gesture (PlayIdleEx plays it outright) on an NPC walking its package overrides the walk but not
	// the motion: it slid off in a straight line, through walls, at the speed of a car. Gestures only
	// for someone standing still: where they were a moment ago is checked before each one.
	constexpr ULONGLONG kStillEveryMs = 250;
	constexpr float kStillUnits = 4.0f;  // moved less than this in kStillEveryMs: standing

	struct Speaking
	{
		ULONGLONG until = 0;
		ULONGLONG nextGesture = 0;
		bool gestures = false;
		float x = 0, y = 0;     // where they were at `seenAt`
		ULONGLONG seenAt = 0;
		bool moving = true;     // until two looks show them standing
		int mouth = 0;  // the jaw phoneme's intensity last set, 0..100
		ULONGLONG nextMouth = 0;
	};
	std::unordered_map<UInt32, Speaking> g_speaking;

	// The mouth follows the voice: our clips have no .lip files, so the game won't move it. The vanilla
	// ModifyFaceGen (MFG) command opens the jaw (phoneme Aah) as wide as the clip is loud right then.
	constexpr ULONGLONG kMouthEveryMs = 80;  // ~12 updates a second; each one compiles a console line
	constexpr int kMouthStep = 10;           // only whole steps of intensity: fewer commands
	constexpr int kMouthWidest = 80;         // fully open looks like a yawn
	bool g_mouthWorks = true;

	void SetMouth(TESObjectREFR* npc, Speaking& speaking, int intensity)
	{
		if (!g_mouthWorks || intensity == speaking.mouth)
			return;
		char line[48];
		sprintf_s(line, "ModifyFaceGen Phoneme 0 %d", intensity);
		// Not through Run(): that logs every line, and this runs many times a second.
		if (!(g_console && g_console->RunScriptLine2(line, npc, true)))
		{
			g_mouthWorks = false;
			_MESSAGE("ModifyFaceGen failed on %08X: mouths won't move with the voices", npc->refID);
			return;
		}
		speaking.mouth = intensity;
	}

	void UpdateMouth(TESObjectREFR* npc, Speaking& speaking, ULONGLONG now)
	{
		if (now < speaking.nextMouth)
			return;
		speaking.nextMouth = now + kMouthEveryMs;
		const auto mouth = fnvai::audio::Speaking();
		const float open = mouth && mouth->refId == npc->refID ? mouth->open : 0.0f;
		SetMouth(npc, speaking, static_cast<int>(open * kMouthWidest / kMouthStep + 0.5f) * kMouthStep);
	}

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
				{
					SetMouth(npc, speaking, 0);  // shut it, or it stays as it was on the last word
					Run("StopLook", npc);
				}
				it = g_speaking.erase(it);
				continue;
			}
			UpdateMouth(npc, speaking, now);
			if (now >= speaking.seenAt + kStillEveryMs)
			{
				const float dx = npc->posX - speaking.x, dy = npc->posY - speaking.y;
				speaking.moving = speaking.seenAt == 0 || dx * dx + dy * dy > kStillUnits * kStillUnits;
				speaking.x = npc->posX;
				speaking.y = npc->posY;
				speaking.seenAt = now;
			}
			if (speaking.gestures && now >= speaking.nextGesture && !speaking.moving && fnvai::CanGesture(npc))
			{
				const char* gesture = kTalkGestures[now % std::size(kTalkGestures)];
				PlayIdle(npc, gesture);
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

	// Every few seconds while the player just walks around: who is near, so the companion can let one
	// of them start a conversation (initiative.py). Not in menus, dialogue or while push-to-talk is held.
	// A co-op session starts, ends, or someone joins or leaves well after the hello: tell the companion,
	// and tell it again after reconnecting (it forgets with the connection). Checked about once a second.
	ULONGLONG g_coopCheckedAt = 0;
	bool g_coopWasConnected = false;

	void PollCoop()
	{
		const bool connected = g_bridge.IsConnected();
		const bool reconnected = connected && !g_coopWasConnected;
		g_coopWasConnected = connected;
		const ULONGLONG now = GetTickCount64();
		if (!connected || (!reconnected && now - g_coopCheckedAt < 1000))
			return;
		g_coopCheckedAt = now;
		fnvai::json state = fnvai::coop::Changed(reconnected);
		if (!state.is_null())
			g_bridge.Send({{"type", "coop"}, {"state", std::move(state)}});
	}

	void LookAround()
	{
		const ULONGLONG now = GetTickCount64();
		if (!g_lookAroundMs || now - g_lookedAroundAt < g_lookAroundMs)
			return;
		g_lookedAroundAt = now;
		if (g_pushToTalkHeld || !GameHasFocus() || GamePaused() || ConsoleManager::GetSingleton()->IsConsoleOpen()
			|| !PlayerCharacter::GetSingleton())
			return;
		for (UInt32 menu : {kMenuType_Dialog, kMenuType_Barter, kMenuType_Container})
		{
			if (InterfaceManager::IsMenuVisible(menu))
				return;
		}
		fnvai::json nearby = fnvai::NearbyActors(g_scanRadius, kMaxNearby);
		AdoptFollowers(nearby);
		g_bridge.Send({
			{"type", "look_around"},
			{"nearby", std::move(nearby)},
			{"bodies", fnvai::NearbyBodies(g_scanRadius, kMaxNearby)},
			{"player", fnvai::DescribePlayer()},
			{"quests", fnvai::QuestStates()},
		});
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
				KeepAwake(message.value("ref_id", 0u));
				ShowLine(message.value("speaker", "?"), message.value("text", ""));
			}
			else if (type == "npc_wake")
			{
				Wake(message.value("ref_id", 0u));
			}
			else if (type == "player_said")
			{
				// Console only: corner notifications play one at a time, and the
				// NPC's answer should not wait behind the player's own words.
				PrintToConsole(fnvai::FromUtf8("> " + message.value("text", "")));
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
			else if (type == "camp_sync")
			{
				OnCampSync(message);
			}
			else if (type == "watch_quests")
			{
				fnvai::WatchQuests(message.value("quests", fnvai::json::array()));
			}
			else if (type == "notice")
			{
				ShowNotification(fnvai::FromUtf8(message.value("text", "")), 2.0f);
			}
			else if (type == "error")
			{
				PrintToConsole(fnvai::FromUtf8("FNVAI: " + message.value("text", "unknown error")));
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
			fnvai::coop::Init();
			g_bridge.SetHello({
				{"type", "hello"},
				{"protocol", kProtocolVersion},
				{"plugin_version", kPluginVersion},
				{"language_probe", fnvai::LanguageProbe()},
				{"data_dir", DataDirUtf8()},
				{"audio", g_audioReady},  // can play NPC voices in the game itself
				// New Vegas Co-op (all plugins are loaded by now). Its session starts later: see PollCoop.
				{"coop", fnvai::coop::State()},
			});
			g_bridge.Start(g_host, g_port);
			break;
		case NVSEMessagingInterface::kMessage_PostLoadGame:
			ReleaseBystanders();  // a save from mid-fight still has them at Assistance 0
			g_woken.clear();
			// Who follows or waits in this save, so the companion knows as well as the game does.
			g_bridge.Send({{"type", "game_loaded"}, {"player", fnvai::DescribePlayer()}, {"escorted", EscortedList()}});
			break;
		case NVSEMessagingInterface::kMessage_MainGameLoop:
			PollPushToTalk();
			ProcessIncoming();
			UpdateAudio();
			UpdateSpeaking();
			UpdateDuels();
			PollBarter();
			PollShare();
			KeepFollowersFollowing();
			LetSleepersSleep();
			BurnOutCampfires();
			TendBedrolls();
			TendMirrors();
			ReportCamp();
			LookAround();
			PollCoop();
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
		{"bodies", fnvai::NearbyBodies(g_scanRadius, kMaxNearby)},
		{"places", fnvai::NearbyPlaces(kPlaceRadius, kMaxPlaces)},
		{"player", fnvai::DescribePlayer()},
		{"inventory", fnvai::PlayerInventory(kMaxInventory)},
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
	// As early as possible: models load while the game does, and the bridge connects once it's up.
	fnvai::autostart::Start(g_autoStart, g_host, g_port);
	LoadBystanders();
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
	fnvai::SetEscortLookup(EscortOf);
	fnvai::SetActorExtras(CampExtras);
	fnvai::SetQuestConditions(evalOf("GetStageDone"), evalOf("GetQuestCompleted"), evalOf("GetQuestRunning"),
		evalOf("GetStage"));
	fnvai::SetActorConditions(evalOf("GetDead"), evalOf("GetLOS"), evalOf("IsInCombat"), evalOf("GetItemCount"),
		evalOf("GetSitting"), evalOf("GetActorValue"), evalOf("GetPlayerTeammate"));
	fnvai::SetFactionConditions(evalOf("GetReputation"), evalOf("GetReputationThreshold"),
		evalOf("GetPCFactionAttack"), evalOf("GetPCFactionMurder"), evalOf("GetPCEnemyofFaction"));
	fnvai::SetStateConditions(evalOf("GetCurrentAIProcedure"), evalOf("GetHealthPercentage"), evalOf("GetSleeping"));
	g_console = static_cast<NVSEConsoleInterface*>(nvse->QueryInterface(kInterface_Console));
	g_serialization = static_cast<NVSESerializationInterface*>(nvse->QueryInterface(kInterface_Serialization));
	if (g_serialization)
	{
		g_serialization->SetSaveCallback(g_pluginHandle, SaveFollowers);
		g_serialization->SetLoadCallback(g_pluginHandle, LoadFollowers);
		g_serialization->SetNewGameCallback(g_pluginHandle, NewGameNoFollowers);
	}

	nvse->SetOpcodeBase(g_opcodeBase);
	/*+0*/ if (!nvse->RegisterCommand(&kCommandInfo_AISay))
		_ERROR("AISay could not be registered at %04X: change [Plugin] OpcodeBase in FNVAI.ini", g_opcodeBase);
	return true;
}
