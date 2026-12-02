#include "Coop.h"

#include "nvcoop/NVCoopApi.h"

#include <windows.h>

#include <cstddef>  // offsetof

#include "PluginAPI.h"  // _MESSAGE

#include <string>

namespace fnvai::coop
{
	namespace
	{
		constexpr std::uint32_t kNeeded = 1;  // the oldest co-op API FNVAI works with
		bool g_loaded = false;
		const NVCoopApi* g_api = nullptr;

		bool HasPlayerRefs()
		{
			return g_api && g_api->version >= 2 && g_api->size >= offsetof(NVCoopApi, PlayerRefOf) + sizeof(void*);
		}
		json g_sent;  // what Changed() returned last

		const char* RoleName(NVCoopRole role)
		{
			switch (role)
			{
			case NVCoopRole_Host:
				return "host";
			case NVCoopRole_Friend:
				return "friend";
			default:
				return "none";
			}
		}
	}

	void Init()
	{
		HMODULE dll = GetModuleHandleA("NVCoop.dll");
		g_loaded = dll != nullptr;
		using GetApi = const NVCoopApi*(__cdecl*)(std::uint32_t);
		auto get = dll ? reinterpret_cast<GetApi>(GetProcAddress(dll, "NVCoop_GetApi")) : nullptr;
		g_api = get ? get(kNeeded) : nullptr;
		// Version 1's table at least; what later versions added is checked before each use (Has).
		if (g_api && g_api->size < offsetof(NVCoopApi, PlayerRefOf))
			g_api = nullptr;
		if (!g_loaded)
			_MESSAGE("co-op: New Vegas Co-op not loaded");
		else if (g_api)
			_MESSAGE("co-op: New Vegas Co-op loaded, API v%u%s", g_api->version,
				HasPlayerRefs() ? "" : " (no PlayerRefOf: an NPC can't turn on a friend from the host's game)");
		else
			_MESSAGE("co-op: New Vegas Co-op loaded without the API FNVAI needs (an official build, or older "
				"than API v%u): NPCs are treated as in a single-player game", kNeeded);
	}

	json State()
	{
		json state = {{"loaded", g_loaded}, {"api", g_api != nullptr}, {"role", "none"}};
		if (!g_api)
			return state;
		const NVCoopRole role = g_api->Role();
		state["role"] = RoleName(role);
		if (role == NVCoopRole_None)
			return state;
		state["me"] = g_api->MyPlayerId();
		std::uint8_t ids[16];
		const std::uint32_t count = g_api->Players(ids, sizeof(ids));
		json players = json::array();
		for (std::uint32_t i = 0; i < count && i < sizeof(ids); ++i)
		{
			char name[128];
			g_api->PlayerName(ids[i], name, sizeof(name));
			players.push_back({{"id", ids[i]}, {"name", std::string(name)}});
		}
		state["players"] = std::move(players);
		return state;
	}

	json Changed(bool force)
	{
		json state = State();
		if (!force && state == g_sent)
			return nullptr;
		g_sent = state;
		return state;
	}

	std::uint32_t HostRefOf(std::uint32_t localRef)
	{
		return g_api ? g_api->HostRefOf(localRef) : localRef;
	}

	std::uint32_t PlayerRefOf(std::uint8_t id)
	{
		return HasPlayerRefs() ? g_api->PlayerRefOf(id) : 0;
	}

	int PlayerIdOfRef(std::uint32_t ref)
	{
		if (!HasPlayerRefs() || !ref || g_api->Role() == NVCoopRole_None)
			return -1;
		std::uint8_t ids[16];
		const std::uint32_t count = g_api->Players(ids, sizeof(ids));
		for (std::uint32_t i = 0; i < count && i < sizeof(ids); ++i)
			if (ids[i] != g_api->MyPlayerId() && g_api->PlayerRefOf(ids[i]) == ref)
				return ids[i];
		return -1;
	}
}
