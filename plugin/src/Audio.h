#pragma once

#include <cstdint>
#include <optional>
#include <string>

// NPC voices played inside the game: positioned at the speaking NPC, fading with
// distance, panned by where they stand relative to the player, silent while the
// game is paused. XAudio2 + X3DAudio, which ship with Windows.
//
// All functions run on the game thread.
namespace fnvai::audio
{
	bool Init();
	void Shutdown();

	// Queues a 16-bit PCM WAV (as the companion writes them) spoken by `refId`.
	bool Enqueue(std::uint32_t refId, const std::wstring& wavPath, float volume);
	void StopAll();

	struct Position
	{
		float x, y, z;  // game coordinates: x east, y north, z up
	};

	struct Frame
	{
		Position listener;
		float listenerYaw;  // radians, the game's rotZ: 0 = north, clockwise
		float gameVolume;   // master x voice volume from the game's settings
		bool paused;
	};

	struct Started
	{
		std::uint32_t refId;
		double seconds;
	};

	// Call every frame. `emitterOf(refId, out)` returns false once the speaker is gone.
	// Returns the clip that started playing this frame, if any.
	std::optional<Started> Update(const Frame& frame, bool (*emitterOf)(std::uint32_t, Position&));

	struct Mouth
	{
		std::uint32_t refId;
		float open;  // 0 = closed .. 1 = as wide as this clip's loud parts
	};

	// Who is talking right now and how open their mouth should be, from the loudness of the
	// clip at the point it is playing. Nothing while nobody talks (or the game is paused).
	std::optional<Mouth> Speaking();
}
