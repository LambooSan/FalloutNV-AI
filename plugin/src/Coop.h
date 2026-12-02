#pragma once

#include <nlohmann/json.hpp>

#include <cstdint>

// New Vegas Co-op, when it is loaded: FNVAI works alongside it, co-op knows nothing of FNVAI.
// Its read-only API (external/nvcoop/NVCoopApi.h, a copy of the co-op fork's include/NVCoopApi.h)
// says who hosts the session, who is in it, and which of the host's references a local one stands for.
//
// All functions run on the game thread.
namespace fnvai::coop
{
	using json = nlohmann::json;

	// Looks for NVCoop.dll and its API. Call at xNVSE's PostLoad, when every plugin is loaded.
	void Init();

	// {"loaded": NVCoop.dll is in the game, "api": its API answered, "role": "none" | "host" | "friend",
	//  "me": this player's id, "players": [{"id", "name"}]}.
	json State();

	// State() when it differs from what this returned last time (or `force`), else null.
	json Changed(bool force);

	// The host's reference for one in this game: the same id unless this is a friend's game and the
	// host's game made the actor while playing. 0: made here, not a copy of the host's.
	std::uint32_t HostRefOf(std::uint32_t localRef);

	// The actor standing for co-op player `id` in this game (their stand-in; 0x14 for this player).
	// 0: not here, or a co-op build without API v2.
	std::uint32_t PlayerRefOf(std::uint8_t id);

	// The co-op player `ref` stands in for in this game (another player's character as co-op shows it),
	// or -1 for anyone else: a person the companion must not take for an NPC.
	int PlayerIdOfRef(std::uint32_t ref);
}
