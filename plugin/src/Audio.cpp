#include "Audio.h"

#include <Windows.h>
#include <xaudio2.h>
#include <x3daudio.h>

#include <algorithm>
#include <cmath>
#include <deque>
#include <fstream>
#include <vector>

namespace fnvai::audio
{
	namespace
	{
		struct Clip
		{
			std::uint32_t refId = 0;
			std::vector<BYTE> pcm;  // 16-bit mono
			WAVEFORMATEX format{};
			float volume = 1.0f;
			std::vector<float> mouth;  // per kMouthFrameMs: how open the mouth is, 0..1
		};

		constexpr UINT32 kMouthFrameMs = 20;

		// Loudness per 20 ms, scaled so the clip's loud parts (not one shout) open the mouth fully;
		// quiet bits under a noise floor keep it shut between words.
		std::vector<float> MouthOf(const Clip& clip)
		{
			const auto* samples = reinterpret_cast<const std::int16_t*>(clip.pcm.data());
			const size_t count = clip.pcm.size() / 2;
			const size_t frame = (std::max<size_t>)(1, clip.format.nSamplesPerSec * kMouthFrameMs / 1000);
			std::vector<float> rms;
			for (size_t at = 0; at < count; at += frame)
			{
				double sum = 0;
				const size_t end = (std::min)(count, at + frame);
				for (size_t i = at; i < end; ++i)
					sum += static_cast<double>(samples[i]) * samples[i];
				rms.push_back(static_cast<float>(std::sqrt(sum / (end - at)) / 32768.0));
			}
			std::vector<float> sorted = rms;
			std::sort(sorted.begin(), sorted.end());
			const float loud = sorted.empty() ? 0.0f : sorted[sorted.size() * 9 / 10];  // 90th percentile
			const float floor = loud * 0.15f;
			for (float& value : rms)
				value = loud > 0.001f ? (std::clamp)((value - floor) / (loud - floor), 0.0f, 1.0f) : 0.0f;
			return rms;
		}

		IXAudio2* g_engine = nullptr;
		IXAudio2MasteringVoice* g_master = nullptr;
		X3DAUDIO_HANDLE g_x3d{};
		UINT32 g_outputChannels = 2;

		std::deque<Clip> g_queue;
		IXAudio2SourceVoice* g_voice = nullptr;
		Clip g_playing;
		bool g_pausedNow = false;

		// Inverse-distance falloff: full volume within ~3 m, a quarter at ~12 m.
		constexpr float kFullVolumeDistance = 200.0f;  // game units
		constexpr float kSpeakerHeadHeight = 110.0f;   // emit from the head, not the feet
		constexpr float kListenerHeadHeight = 110.0f;

		// Game coordinates (x east, y north, z up) to X3DAudio's (x right, y up, z forward).
		X3DAUDIO_VECTOR ToX3D(float x, float y, float z) { return {x, z, y}; }

		bool ReadWav(const std::wstring& path, Clip& clip)
		{
			std::ifstream file(path, std::ios::binary);
			std::vector<BYTE> data((std::istreambuf_iterator<char>(file)), std::istreambuf_iterator<char>());
			if (data.size() < 12 || memcmp(data.data(), "RIFF", 4) || memcmp(data.data() + 8, "WAVE", 4))
				return false;
			bool haveFormat = false;
			for (size_t at = 12; at + 8 <= data.size();)
			{
				const UInt32 size = *reinterpret_cast<const UInt32*>(&data[at + 4]);
				const BYTE* body = &data[at + 8];
				if (at + 8 + size > data.size())
					break;
				if (!memcmp(&data[at], "fmt ", 4) && size >= 16)
				{
					memcpy(&clip.format, body, 16);
					clip.format.cbSize = 0;
					haveFormat = true;
				}
				else if (!memcmp(&data[at], "data", 4))
				{
					clip.pcm.assign(body, body + size);
				}
				at += 8 + size + (size & 1);
			}
			return haveFormat && clip.format.wFormatTag == WAVE_FORMAT_PCM && clip.format.nChannels == 1
				&& clip.format.wBitsPerSample == 16 && !clip.pcm.empty();
		}

		void DestroyVoice()
		{
			if (g_voice)
			{
				g_voice->DestroyVoice();
				g_voice = nullptr;
			}
		}

		bool StartNext()
		{
			while (!g_queue.empty())
			{
				g_playing = std::move(g_queue.front());
				g_queue.pop_front();
				if (FAILED(g_engine->CreateSourceVoice(&g_voice, &g_playing.format)))
				{
					g_voice = nullptr;
					continue;
				}
				XAUDIO2_BUFFER buffer{};
				buffer.AudioBytes = static_cast<UINT32>(g_playing.pcm.size());
				buffer.pAudioData = g_playing.pcm.data();
				buffer.Flags = XAUDIO2_END_OF_STREAM;
				if (FAILED(g_voice->SubmitSourceBuffer(&buffer)) || FAILED(g_voice->Start()))
				{
					DestroyVoice();
					continue;
				}
				return true;
			}
			return false;
		}

		void Position3D(const Frame& frame, const Position& speaker)
		{
			X3DAUDIO_LISTENER listener{};
			listener.Position = ToX3D(frame.listener.x, frame.listener.y, frame.listener.z + kListenerHeadHeight);
			listener.OrientFront = {std::sin(frame.listenerYaw), 0.0f, std::cos(frame.listenerYaw)};
			listener.OrientTop = {0.0f, 1.0f, 0.0f};

			X3DAUDIO_EMITTER emitter{};
			emitter.Position = ToX3D(speaker.x, speaker.y, speaker.z + kSpeakerHeadHeight);
			emitter.OrientFront = {0.0f, 0.0f, 1.0f};
			emitter.OrientTop = {0.0f, 1.0f, 0.0f};
			emitter.ChannelCount = 1;
			emitter.CurveDistanceScaler = kFullVolumeDistance;
			emitter.DopplerScaler = 0.0f;

			std::vector<float> matrix(g_outputChannels);
			X3DAUDIO_DSP_SETTINGS dsp{};
			dsp.SrcChannelCount = 1;
			dsp.DstChannelCount = g_outputChannels;
			dsp.pMatrixCoefficients = matrix.data();
			X3DAudioCalculate(g_x3d, &listener, &emitter, X3DAUDIO_CALCULATE_MATRIX, &dsp);
			g_voice->SetOutputMatrix(g_master, 1, g_outputChannels, matrix.data());
		}
	}

	bool Init()
	{
		CoInitializeEx(nullptr, COINIT_MULTITHREADED);
		if (FAILED(XAudio2Create(&g_engine, 0, XAUDIO2_DEFAULT_PROCESSOR)))
			return false;
		if (FAILED(g_engine->CreateMasteringVoice(&g_master)))
		{
			Shutdown();
			return false;
		}
		DWORD channelMask = 0;
		g_master->GetChannelMask(&channelMask);
		XAUDIO2_VOICE_DETAILS details{};
		g_master->GetVoiceDetails(&details);
		g_outputChannels = details.InputChannels;
		return SUCCEEDED(X3DAudioInitialize(channelMask, X3DAUDIO_SPEED_OF_SOUND, g_x3d));
	}

	void Shutdown()
	{
		StopAll();
		if (g_master)
		{
			g_master->DestroyVoice();
			g_master = nullptr;
		}
		if (g_engine)
		{
			g_engine->Release();
			g_engine = nullptr;
		}
	}

	bool Enqueue(std::uint32_t refId, const std::wstring& wavPath, float volume)
	{
		if (!g_engine)
			return false;
		Clip clip;
		clip.refId = refId;
		clip.volume = volume;
		if (!ReadWav(wavPath, clip))
			return false;
		clip.mouth = MouthOf(clip);
		g_queue.push_back(std::move(clip));
		return true;
	}

	void StopAll()
	{
		g_queue.clear();
		DestroyVoice();
	}

	std::optional<Started> Update(const Frame& frame, bool (*emitterOf)(std::uint32_t, Position&))
	{
		if (!g_engine)
			return std::nullopt;

		if (frame.paused != g_pausedNow)
		{
			g_pausedNow = frame.paused;
			if (g_voice)
				frame.paused ? g_voice->Stop() : g_voice->Start();
		}
		if (frame.paused)
			return std::nullopt;

		std::optional<Started> started;
		if (g_voice)
		{
			XAUDIO2_VOICE_STATE state{};
			g_voice->GetState(&state);
			if (state.BuffersQueued == 0)
				DestroyVoice();
		}
		if (!g_voice && StartNext())
		{
			const double seconds = static_cast<double>(g_playing.pcm.size())
				/ (g_playing.format.nSamplesPerSec * 2.0);
			started = Started{g_playing.refId, seconds};
		}
		if (g_voice)
		{
			Position speaker{};
			if (!emitterOf(g_playing.refId, speaker))
			{
				DestroyVoice();  // the speaker died or is gone: don't keep talking from thin air
				return started;
			}
			g_voice->SetVolume(g_playing.volume * frame.gameVolume);
			Position3D(frame, speaker);
		}
		return started;
	}

	std::optional<Mouth> Speaking()
	{
		if (!g_voice || g_pausedNow || g_playing.mouth.empty())
			return std::nullopt;
		XAUDIO2_VOICE_STATE state{};
		g_voice->GetState(&state);
		const UINT64 frame = state.SamplesPlayed * 1000 / g_playing.format.nSamplesPerSec / kMouthFrameMs;
		if (frame >= g_playing.mouth.size())
			return std::nullopt;
		return Mouth{g_playing.refId, g_playing.mouth[static_cast<size_t>(frame)]};
	}
}
