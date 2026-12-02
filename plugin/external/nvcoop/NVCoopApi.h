// New Vegas Co-op by Zyrcxies (https://github.com/Zyrcxies/NewVegasCoop). Reusing this code? See LICENSE: credit and the same license are required.
//
// Read-only API for other xNVSE plugins that want to work alongside co-op (show something to every
// player, act on the host's copy of an NPC...). Co-op does not depend on any of them: nothing here
// runs unless another plugin asks for it.
//
// Copy this header into your plugin. Find the API once co-op is loaded (xNVSE's PostLoad message):
//
//     using GetApi = const NVCoopApi* (__cdecl*)(uint32_t version);
//     HMODULE coop = GetModuleHandleA("NVCoop.dll");
//     auto get = coop ? reinterpret_cast<GetApi>(GetProcAddress(coop, "NVCoop_GetApi")) : nullptr;
//     const NVCoopApi* api = get ? get(NVCOOP_API_VERSION) : nullptr;  // null: no co-op, or too old
//
// Call it from the game's main thread only (a MainGameLoop handler, a script command): co-op changes
// this state there. Strings are UTF-8.

#pragma once

#include <cstdint>

#define NVCOOP_API_VERSION 2  // 2: PlayerRefOf

extern "C"
{
    enum NVCoopRole : int32_t
    {
        NVCoopRole_None = 0,    // not in a session (or a friend still joining)
        NVCoopRole_Host = 1,    // this game runs the world: NPCs' AI, quests, time
        NVCoopRole_Friend = 2,  // joined someone's game: their NPCs are mirrored here
    };

    struct NVCoopApi
    {
        uint32_t size;     // sizeof(NVCoopApi) of the co-op build: later versions only add fields at the end
        uint32_t version;  // NVCOOP_API_VERSION of the co-op build

        NVCoopRole (__cdecl* Role)();
        // This player's id in the session; the host is always 0.
        uint8_t (__cdecl* MyPlayerId)();
        // Ids of everyone in the session, this player too. Returns how many there are (may exceed `max`).
        uint32_t (__cdecl* Players)(uint8_t* ids, uint32_t max);
        // A player's name, cut to fit and always terminated. Returns its full length in bytes.
        uint32_t (__cdecl* PlayerName)(uint8_t id, char* buffer, uint32_t size);

        // Which of the host's references a reference in this game stands for. Ones from the game's or a
        // mod's files have the same id everywhere; an actor the host's game made while playing is copied
        // here under another id. 0: one made in this game that isn't a copy. On the host: `localRef`.
        uint32_t (__cdecl* HostRefOf)(uint32_t localRef);
        // The other way round: this game's reference for the host's `hostRef`. 0: none here (yet).
        uint32_t (__cdecl* LocalRefOf)(uint32_t hostRef);

        // --- version 2 (check `version` >= 2 and `size` before calling) ---

        // The actor standing for player `id` in this game: this player's own character (0x14) for
        // MyPlayerId(), else the stand-in co-op shows for them. 0: not here (another area, or no such player).
        uint32_t (__cdecl* PlayerRefOf)(uint8_t id);
    };

    // The API if this co-op build provides `version` or later, else null.
    __declspec(dllexport) const NVCoopApi* __cdecl NVCoop_GetApi(uint32_t version);
}
