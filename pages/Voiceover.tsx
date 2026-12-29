import React, { useState, useRef, useEffect } from 'react';
import toast from 'react-hot-toast';
import { generateSpeech, playAudio, convertAudioBlobToWav } from '../services/geminiService';
import { CREDIT_COSTS, ContentType } from '../types';
import { auth } from '../services/firebase';
import { logGeneration } from '../services/supabase';
import { analyzeVoice, startRecording, type VoiceProfile } from '../services/voiceClone';
import {
  getVoxCPMStatus,
  createVoxCPMVoiceClone,
  synthesizeVoxCPMSpeech,
  getActiveVoxCPMUrl,
  setCustomVoxCPMUrl,
  pingVoxCPMUrl,
  resetVoxCPMUrlToEnv,
  clearSavedVoxCPMUrl,
  type VoxCPMStatus,
  type VoxCPMTestResult
} from '../services/voiceCloneApi';
import {
  Sparkles,
  Mic,
  Upload,
  Play,
  Square,
  Download,
  Trash2,
  CheckCircle2,
  Volume2,
  RefreshCw,
  Server,
  ExternalLink,
  X,
  Settings2,
  HelpCircle,
  AlertCircle,
  Clipboard,
  Check,
  Zap,
  History
} from 'lucide-react';
import { saveModuleHistory } from '../services/moduleHistory';
import { ModuleHistoryModal } from '../components/ModuleHistoryModal';

interface VoiceoverProps {
  onSpendCredits: (amount: number) => boolean;
}

const Voiceover: React.FC<VoiceoverProps> = ({ onSpendCredits }) => {
  const [text, setText] = useState('');
  const [characterId, setCharacterId] = useState('thiha_mm');
  const [tone, setTone] = useState('recap_trend');
  const [selectedEngine, setSelectedEngine] = useState<'auto' | 'voxcpm' | 'gemini'>('auto');
  const [failedVoxcpmError, setFailedVoxcpmError] = useState<string | null>(null);

  // Advanced Controls: -100% to 100%
  const [voiceSpeed, setVoiceSpeed] = useState(0);
  const [voicePitch, setVoicePitch] = useState(0);

  const [isProcessing, setIsProcessing] = useState(false);
  const [processingStage, setProcessingStage] = useState<string | null>(null);
  const [isPreviewing, setIsPreviewing] = useState<string | null>(null);
  const [audioUrl, setAudioUrl] = useState<string | null>(null);
  const [lastUsedEngine, setLastUsedEngine] = useState<string>('Gemini 3.1 Flash Speech');
  const [error, setError] = useState<string | null>(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [isDropdownOpen, setIsDropdownOpen] = useState(false);
  const [countdown, setCountdown] = useState<number | null>(null);
  const [showHistory, setShowHistory] = useState(false);

  // --- Simplified Sample Voice & Narration Style State ---
  const [sampleFile, setSampleFile] = useState<File | null>(null);
  const [sampleAudioUrl, setSampleAudioUrl] = useState<string | null>(null);
  const [analyzedProfile, setAnalyzedProfile] = useState<VoiceProfile | null>(null);
  const [isRecording, setIsRecording] = useState(false);
  const [isAnalyzing, setIsAnalyzing] = useState(false);
  const [sampleStatus, setSampleStatus] = useState<string | null>(null);

  // VoxCPM Status & Connection State
  const [voxcpmOnline, setVoxcpmOnline] = useState<boolean>(false);
  const [voxcpmStatus, setVoxcpmStatus] = useState<VoxCPMStatus | null>(null);
  const [voxcpmLatency, setVoxcpmLatency] = useState<number | null>(null);
  const [isVoxcpmModalOpen, setIsVoxcpmModalOpen] = useState<boolean>(false);
  const [inputVoxcpmUrl, setInputVoxcpmUrl] = useState<string>('');
  const [isCheckingVoxcpm, setIsCheckingVoxcpm] = useState<boolean>(false);
  const [voxcpmCheckMsg, setVoxcpmCheckMsg] = useState<{ text: string; ok: boolean } | null>(null);

  const audioCtxRef = useRef<AudioContext | null>(null);
  const dropdownRef = useRef<HTMLDivElement>(null);
  const isMounted = useRef(true);

  // VoxCPM GPU Server Connection Check
  const checkVoxCPM = async () => {
    try {
      const status = await getVoxCPMStatus();
      if (isMounted.current) {
        setVoxcpmOnline(!!status?.online);
        setVoxcpmStatus(status || null);
        if (status?.latencyMs) setVoxcpmLatency(status.latencyMs);
      }
    } catch {
      if (isMounted.current) {
        setVoxcpmOnline(false);
        setVoxcpmStatus(null);
      }
    }
  };

  const handleSaveAndTestVoxCPM = async (urlToTest?: string) => {
    const targetUrl = (urlToTest !== undefined ? urlToTest : inputVoxcpmUrl).trim();
    setIsCheckingVoxcpm(true);
    setVoxcpmCheckMsg(null);
    try {
      const result = await pingVoxCPMUrl(targetUrl);
      if (result.online && result.status) {
        setCustomVoxCPMUrl(targetUrl);
        setInputVoxcpmUrl(targetUrl);
        setVoxcpmOnline(true);
        setVoxcpmStatus(result.status);
        setVoxcpmLatency(result.latencyMs || null);
        setVoxcpmCheckMsg({
          text: `ချိတ်ဆက်မှု အောင်မြင်ပါသည်! (${result.status.engine} • ${result.status.device} • ${result.latencyMs}ms)`,
          ok: true
        });
        toast.success('VoxCPM GPU ချိတ်ဆက်မှု အောင်မြင်ပါသည်!');
      } else {
        setVoxcpmOnline(false);
        setVoxcpmStatus(null);
        setVoxcpmCheckMsg({
          text: result.error || 'မချိတ်ဆက်နိုင်သေးပါ။ URL မှန်ကန်မှုနှင့် Colab Notebook Run နေခြင်းရှိမရှိ စစ်ဆေးပေးပါ။',
          ok: false
        });
        if (result.isNgrokExpired) {
          toast.error('ngrok tunnel သက်တမ်းကုန်သွားပါပြီ (ERR_NGROK_3200)');
        }
      }
    } catch (err: any) {
      setVoxcpmOnline(false);
      setVoxcpmStatus(null);
      setVoxcpmCheckMsg({
        text: err?.message || 'Server သို့ ချိတ်ဆက်၍မရပါ (Network Error)',
        ok: false
      });
    } finally {
      setIsCheckingVoxcpm(false);
    }
  };

  const handleResetToEnv = async () => {
    const envUrl = resetVoxCPMUrlToEnv();
    setInputVoxcpmUrl(envUrl);
    toast('.env URL သို့ ပြန်လည်ပြောင်းလဲလိုက်ပါသည်');
    if (envUrl) {
      await handleSaveAndTestVoxCPM(envUrl);
    } else {
      setVoxcpmOnline(false);
      setVoxcpmStatus(null);
      setVoxcpmCheckMsg({ text: '.env တွင် VITE_VOXCPM_URL ထည့်သွင်းထားခြင်း မရှိပါ', ok: false });
    }
  };

  const handleClearSavedUrl = () => {
    clearSavedVoxCPMUrl();
    const envUrl = (import.meta.env.VITE_VOXCPM_URL || '').trim();
    setInputVoxcpmUrl(envUrl);
    setVoxcpmCheckMsg({ text: 'သိမ်းဆည်းထားသော Cache URL ကို ရှင်းလင်းပြီးပါပြီ', ok: true });
    toast('Saved URL ရှင်းလင်းပြီးပါပြီ');
    void checkVoxCPM();
  };

  const handlePasteClipboardUrl = async () => {
    try {
      const text = await navigator.clipboard.readText();
      const trimmed = text.trim();
      if (trimmed.startsWith('http://') || trimmed.startsWith('https://')) {
        setInputVoxcpmUrl(trimmed);
        toast.success('URL ကို Paste လုပ်ပြီး စစ်ဆေးနေပါသည်...');
        await handleSaveAndTestVoxCPM(trimmed);
      } else {
        toast.error('Clipboard ထဲတွင် တရားဝင်သော URL (http/https) မရှိပါ');
      }
    } catch {
      toast.error('Clipboard access ခွင့်ပြုချက် မရရှိပါ');
    }
  };

  useEffect(() => {
    isMounted.current = true;
    checkVoxCPM();
    const interval = setInterval(checkVoxCPM, 15000);
    return () => {
      isMounted.current = false;
      clearInterval(interval);
    };
  }, []);

  const MAX_CHARS = 15000;

  const characters = [
    {
      id: 'thiha_mm',
      name: 'THIHA',
      baseVoice: 'Fenrir',
      desc: 'Powerful & Commanding',
      bio: 'သတင်း၊ ကြေညာချက်များနှင့် movie recap အတွက် ခန့်ညားဩဇာရှိသောအသံ'
    },
    {
      id: 'nilar_mm',
      name: 'NILAR',
      baseVoice: 'Kore',
      desc: 'Sweet & Natural',
      bio: 'ချိုသာကြည်လင်အေးချမ်းသော အသံ'
    },
    {
      id: 'minkhant_mm',
      name: 'MIN KHANT',
      baseVoice: 'Puck',
      desc: 'Energetic & Youthful',
      bio: 'တက်ကြွမြူးကြွသော လူငယ် movie recap စတိုင်'
    },
    {
      id: 'maythu_mm',
      name: 'MAY THU',
      baseVoice: 'Zephyr',
      desc: 'Soft & Poetic',
      bio: 'နူးညံ့သိမ်မွေ့သော ပုံပြင်ပြော အသံ'
    },
    {
      id: 'mya_mm',
      name: 'MYA',
      baseVoice: 'Kore',
      desc: 'မြန်မာပီသ အသံ (Female)',
      bio: 'မြန်မာစကားပီသကျကျန်ကျန် ပြောတတ်သော အသံ'
    },
    {
      id: 'nyeins_mm',
      name: 'NYEIN',
      baseVoice: 'Alnilam',
      desc: 'မြန်မာပီသ အသံ (Male)',
      bio: 'မြန်မာအချကျအလက်နဲ့ ပီပြင်ခိုင်မာလေးနက်တဲ့ ယောက်္ကျားအသံ'
    },
    {
      id: 'charon_main',
      name: 'CHARON',
      baseVoice: 'Charon',
      desc: 'Deep & Cinematic',
      bio: 'Cinematic deep male voice for global content'
    },
  ];

  const NARRATION_TONES = [
    { id: 'sample_match', name: 'နမူနာအသံ စတိုင် (Sample Tone)', desc: 'နမူနာအသံမှ စကားပြောပုံ၊ ဟန်ပန်နှင့် အသံအနေအထားကို တိုက်ရိုက်ကူးယူမည်' },
    { id: 'recap_trend', name: 'Trending Movie Recap', desc: 'ခေတ်စားနေတဲ့ စတိုင်' },
    { id: 'hype_viral', name: 'Viral Hype', desc: 'အရှိန်ပြင်း ဆွဲဆောင်မှု' },
    { id: 'comedy_laugh', name: 'Comedy Recap', desc: 'ဟာသနှော စောင်းမြောင်း' },
    { id: 'thrilling', name: 'Action Thriller', desc: 'ရင်ဖို စိတ်လှုပ်ရှား' },
    { id: 'mystery', name: 'Mystery Suspense', desc: 'သည်းထိတ် လျှို့ဝှက်' },
    { id: 'professional', name: 'Formal News', desc: 'သတင်းကြေညာ သံ' },
  ];

  useEffect(() => {
    if (countdown === null) return;
    if (countdown <= 0) {
      setCountdown(null);
      setError(null);
      return;
    }
    const timer = setTimeout(() => {
      setCountdown(prev => (prev !== null ? prev - 1 : null));
    }, 1000);
    return () => clearTimeout(timer);
  }, [countdown]);

  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(event.target as Node)) {
        setIsDropdownOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
    };
  }, []);

  // Handle sample voice upload and auto-analyze
  const handleSampleFileUpload = async (file: File) => {
    if (!file) return;
    if (!file.type.startsWith('audio/') && !file.name.match(/\.(mp3|wav|m4a|ogg|webm)$/i)) {
      setSampleStatus('အသံဖိုင် (MP3/WAV/M4A/OGG) သာ တင်သွင်းပါ');
      return;
    }
    if (sampleAudioUrl) URL.revokeObjectURL(sampleAudioUrl);

    const url = URL.createObjectURL(file);
    setSampleFile(file);
    setSampleAudioUrl(url);
    setIsAnalyzing(true);
    setSampleStatus('အသံလှိုင်းနှင့် Narration Style ကို စတင်စစ်ဆေးနေပါသည်...');
    setError(null);

    try {
      const profile = await analyzeVoice(url, file.name.replace(/\.[^/.]+$/, ''));
      setAnalyzedProfile(profile);

      // Auto-switch to the prebuilt character voice that closest matches the sample's pitch & gender
      if (profile.recommendedCharId) {
        setCharacterId(profile.recommendedCharId);
      }

      // Auto-set tone to sample_match
      setTone('sample_match');

      // Adjust speed & pitch offset to match the reference audio
      if (profile.traits.pace === 'fast') {
        setVoiceSpeed(15);
      } else if (profile.traits.pace === 'slow') {
        setVoiceSpeed(-10);
      } else {
        setVoiceSpeed(0);
      }

      const pitchDiff = Math.round(((profile.traits.pitchHz - 150) / 150) * 30);
      setVoicePitch(Math.max(-25, Math.min(25, pitchDiff)));

      const matchedCharName = characters.find(c => c.id === profile.recommendedCharId)?.name || 'Matching Voice';
      setSampleStatus(`🎯 နမူနာအသံနှင့် အကိုက်ညီဆုံးအသံ (${matchedCharName}) ကို ရွေးချယ်ပြီး လူစကားပြောသဘာဝအတိုင်း စတိုင်ကို ချိတ်ဆက်ပေးလိုက်ပါပြီ (${Math.round(profile.traits.pitchHz)}Hz • ${profile.traits.tone} tone)`);
    } catch (err: unknown) {
      console.warn('Sample voice analysis error:', err);
      setSampleStatus('Sample voice မှတ်တမ်းတင်ပြီးပါပြီ (စကားပြောဟန်ပန်ကို အလိုအလျောက် သုံးစွဲပါမည်)');
      setTone('sample_match');
      setAnalyzedProfile({
        id: crypto.randomUUID(),
        name: file.name,
        createdAt: Date.now(),
        durationSeconds: 10,
        traits: { gender: 'unknown', pitchHz: 160, tone: 'warm', energy: 'energetic', pace: 'fast' },
        prompt: "Speak in the exact energetic movie recap narration style matched from the reference sample audio."
      });
    } finally {
      setIsAnalyzing(false);
    }
  };

  const handleMicRecord = async () => {
    if (isRecording) return;
    setIsRecording(true);
    setSampleStatus('မိုက်ခရိုဖုန်းဖြင့် အသံသွင်းနေပါသည် (၅ မှ ၁၅ စက္ကန့် စကားပြောပါ)...');
    try {
      const { stop } = await startRecording();
      (window as unknown as { __sampleRecordingStop?: () => Promise<string | Blob> }).__sampleRecordingStop = stop;
    } catch {
      setIsRecording(false);
      setSampleStatus('မိုက်ခရိုဖုန်း အသုံးပြုခွင့် မရရှိပါ');
    }
  };

  const handleStopMicRecord = async () => {
    const stopFn = (window as unknown as { __sampleRecordingStop?: () => Promise<string | Blob> }).__sampleRecordingStop;
    if (!stopFn) { setIsRecording(false); return; }
    try {
      const data = await stopFn();
      let blob: Blob;
      if (typeof data === 'string') {
        const res = await fetch(data);
        blob = await res.blob();
      } else {
        blob = data as Blob;
      }
      let wavBlob = blob;
      try {
        wavBlob = await convertAudioBlobToWav(blob);
      } catch (wavErr) {
        console.warn('Could not convert mic recording to WAV:', wavErr);
      }
      const file = new File([wavBlob], 'my_voice_sample.wav', { type: 'audio/wav' });
      setIsRecording(false);
      await handleSampleFileUpload(file);
    } catch {
      setIsRecording(false);
      setSampleStatus('အသံသွင်းယူမှု မအောင်မြင်ပါ');
    }
  };

  const handleClearSample = () => {
    if (sampleAudioUrl) URL.revokeObjectURL(sampleAudioUrl);
    setSampleFile(null);
    setSampleAudioUrl(null);
    setAnalyzedProfile(null);
    setSampleStatus(null);
  };

  const handlePaste = async () => {
    try {
      const clipboardText = await navigator.clipboard.readText();
      setText(clipboardText.slice(0, MAX_CHARS));
    } catch {
      setError("Clipboard access denied.");
    }
  };

  const handleClear = () => {
    setText('');
    setAudioUrl(null);
    stopAudio();
  };

  const stopAudio = () => {
    if (audioCtxRef.current) { audioCtxRef.current.close(); audioCtxRef.current = null; }
    setIsPlaying(false);
    setIsPreviewing(null);
  };

  const togglePlayback = async () => {
    if (isPlaying) stopAudio();
    else if (audioUrl) {
      try {
        setIsPlaying(true);
        const { ctx } = await playAudio(audioUrl, () => { setIsPlaying(false); audioCtxRef.current = null; });
        audioCtxRef.current = ctx;
      } catch { setError("Playback error."); setIsPlaying(false); }
    }
  };

  const handlePreviewVoice = async (e: React.MouseEvent, charId: string) => {
    e.stopPropagation();
    if (isPreviewing) {
      if (isPreviewing === charId) {
        stopAudio();
        return;
      }
      stopAudio();
    }

    setIsPreviewing(charId);
    const char = characters.find(c => c.id === charId);
    if (!char) return;

    try {
      const sampleText = char.name.includes('THIHA') || char.name.includes('NILAR') || char.name.includes('MIN KHANT') || char.name.includes('MAY THU')
        ? `မင်္ဂလာပါ။ ကျွန်တော်က ${char.name.split(' ')[0]} ဖြစ်ပြီး Movie Recap အသံသွင်းပေးမယ့် အသံပိုင်ရှင် ဖြစ်ပါတယ်။`
        : `Hello! This is ${char.name}. Ready to record your video narration.`;

      const blobUrl = await generateSpeech(sampleText, char.baseVoice, 0, 0);
      if (isMounted.current) {
        const { ctx } = await playAudio(blobUrl, () => {
          if (isMounted.current) {
            setIsPreviewing(null);
            audioCtxRef.current = null;
          }
          URL.revokeObjectURL(blobUrl);
        });
        audioCtxRef.current = ctx;
      }
    } catch (err: unknown) {
      if (isMounted.current) {
        setError((err as { message?: string })?.message || "Preview failed.");
        setIsPreviewing(null);
      }
    }
  };

  const handleGenerate = async () => {
    if (!text.trim()) {
      setError("ကျေးဇူးပြု၍ စာသားအရင် ရိုက်ထည့်ပါ");
      return;
    }
    setError(null);
    stopAudio();
    if (!onSpendCredits(CREDIT_COSTS[ContentType.VOICEOVER])) {
      setError("လုံလောက်သော Credit မရှိပါ။");
      return;
    }

    setIsProcessing(true);
    setProcessingStage('Movie Recap ဇာတ်ညွှန်းအသံ စတင်ဖန်တီးနေပါသည်...');
    const char = characters.find(c => c.id === characterId);

    const voiceMap: Record<string, string> = {};
    characters.forEach(c => { voiceMap[c.name] = c.baseVoice; });

    const toneObj = NARRATION_TONES.find(t => t.id === tone);
    const toneName = toneObj?.name || tone;

    // Auto-inject analyzed sample voice style prompt & tone mannerisms into Gemini
    const styleInstruction = analyzedProfile
      ? `${analyzedProfile.prompt} [CHOSEN TONE: ${toneName}]. CRITICAL STYLE TRANSFER: Speak adopting the EXACT speaking delivery, pacing, vocal energy, rhythm, and expressive mannerisms of the uploaded reference sample. Maintain natural Burmese cadence, emotional emphasis, inflection points, and dramatic storytelling rhythm.`
      : (tone === 'sample_match' ? 'Speak with natural Burmese movie recap mannerisms, expressive pacing, and energetic storytelling rhythm.' : '');

    try {
      let blobUrl = '';
      let usedEngine = 'Gemini 3.1 Flash Speech';

      // Engine Resolution:
      const voxcpmUrl = getActiveVoxCPMUrl();

      if (selectedEngine === 'voxcpm') {
        // User explicitly chose VoxCPM: must run on VoxCPM only
        if (!voxcpmOnline || !voxcpmUrl) {
          setInputVoxcpmUrl(getActiveVoxCPMUrl());
          const isNgrok = voxcpmUrl.includes('ngrok');
          const errorMsg = isNgrok
            ? 'VoxCPM GPU Server ချိတ်ဆက်မထားပါ (သို့မဟုတ် ngrok tunnel သက်တမ်းကုန်သွားပါသည် - ERR_NGROK_3200)။ ကျေးဇူးပြု၍ URL အသစ် ထည့်သွင်းပေးပါ။'
            : 'VoxCPM Colab GPU Server ချိတ်ဆက်မထားပါ (Offline ဖြစ်နေပါသည်)။ ကျေးဇူးပြု၍ Colab URL အသစ်ကို ထည့်သွင်းပေးပါ။';

          setVoxcpmCheckMsg({ text: errorMsg, ok: false });
          setFailedVoxcpmError(errorMsg);
          setIsVoxcpmModalOpen(true);
          throw new Error(errorMsg);
        }

        setProcessingStage('VoxCPM2 Free GPU ဖြင့် 48kHz စတူဒီယို အသံဖန်တီးနေပါသည်...');
        let voiceIdToUse: string | null = null;
        if (sampleFile) {
          setProcessingStage('VoxCPM2 သို့ နမူနာအသံ ပုံတူကူးယူနေပါသည်...');
          let cleanWavFile = sampleFile;
          try {
            const wavBlob = await convertAudioBlobToWav(sampleFile);
            cleanWavFile = new File([wavBlob], 'sample_voice.wav', { type: 'audio/wav' });
          } catch (convErr) {
            console.warn('Sample WAV conversion skipped:', convErr);
          }

          const registered = await createVoxCPMVoiceClone(
            cleanWavFile.name,
            cleanWavFile,
            `Speak in an energetic movie recap narration style. ${NARRATION_TONES.find(t => t.id === tone)?.name || ''}`
          );
          voiceIdToUse = registered.voiceId;
        }

        setProcessingStage('VoxCPM2 Neural Diffusion ဖြင့် အသံဖန်တီးနေပါသည် (48kHz)...');
        const requestedSpeed = Math.max(0.5, Math.min(2.0, 1.0 + (voiceSpeed / 100)));
        try {
          const audioBlob = await synthesizeVoxCPMSpeech(
            voiceIdToUse,
            text,
            `Energetic movie recap narration. ${NARRATION_TONES.find(t => t.id === tone)?.name || ''}`,
            requestedSpeed
          );
          blobUrl = URL.createObjectURL(audioBlob);
          usedEngine = sampleFile ? 'VoxCPM2 48kHz Neural Clone' : 'VoxCPM2 48kHz Studio';
        } catch (voxErr: any) {
          setFailedVoxcpmError(voxErr?.message || 'VoxCPM အသံထုတ်ယူမှု ပြတ်တောက်သွားပါသည်');
          throw voxErr;
        }

      } else if (selectedEngine === 'auto' && voxcpmOnline && voxcpmUrl) {
        // Smart Auto: VoxCPM is online, so utilize VoxCPM!
        setProcessingStage('VoxCPM2 Free GPU ဖြင့် 48kHz စတူဒီယို အသံဖန်တီးနေပါသည်...');
        try {
          let voiceIdToUse: string | null = null;
          if (sampleFile) {
            setProcessingStage('VoxCPM2 သို့ နမူနာအသံ ပုံတူကူးယူနေပါသည်...');
            let cleanWavFile = sampleFile;
            try {
              const wavBlob = await convertAudioBlobToWav(sampleFile);
              cleanWavFile = new File([wavBlob], 'sample_voice.wav', { type: 'audio/wav' });
            } catch (convErr) {
              console.warn('Sample WAV conversion skipped:', convErr);
            }

            const registered = await createVoxCPMVoiceClone(
              cleanWavFile.name,
              cleanWavFile,
              `Speak in an energetic movie recap narration style. ${NARRATION_TONES.find(t => t.id === tone)?.name || ''}`
            );
            voiceIdToUse = registered.voiceId;
          }

          setProcessingStage('VoxCPM2 Neural Diffusion ဖြင့် အသံဖန်တီးနေပါသည် (48kHz)...');
          const requestedSpeed = Math.max(0.5, Math.min(2.0, 1.0 + (voiceSpeed / 100)));
          const audioBlob = await synthesizeVoxCPMSpeech(
            voiceIdToUse,
            text,
            `Energetic movie recap narration. ${NARRATION_TONES.find(t => t.id === tone)?.name || ''}`,
            requestedSpeed
          );
          blobUrl = URL.createObjectURL(audioBlob);
          usedEngine = sampleFile ? 'VoxCPM2 48kHz Neural Clone' : 'VoxCPM2 48kHz Studio';
        } catch (voxErr) {
          console.warn('Auto mode VoxCPM failed, falling back to Gemini:', voxErr);
          toast.error('VoxCPM ချိတ်ဆက်မှု အဆင်မပြေပါသဖြင့် Gemini ဖြင့် အလိုအလျောက် အစားထိုးထုတ်ယူလိုက်ပါသည်');
          setProcessingStage('Gemini 3.1 AI Speech ဖြင့် အစားထိုး ထုတ်ယူနေပါသည်...');
          blobUrl = await generateSpeech(
            text,
            char?.baseVoice || 'Kore',
            voiceSpeed,
            voicePitch,
            voiceMap,
            tone,
            styleInstruction
          );
          usedEngine = 'Gemini 3.1 Style-Cloned AI Speech';
        }

      } else {
        // Gemini 3.1 AI Speech
        if (selectedEngine === 'auto' && !voxcpmOnline) {
          toast('VoxCPM GPU Offline ဖြစ်နေသဖြင့် Gemini 3.1 Speech ဖြင့် ထုတ်ယူပေးနေပါသည်', { icon: 'ℹ️' });
        }
        setProcessingStage(sampleFile
          ? 'Gemini 3.1 AI Speech (Style Cloned) ဖြင့် အသံကြည်လင်စွာ ထုတ်ယူနေပါသည်...'
          : 'Gemini 3.1 AI Speech ဖြင့် အသံကြည်လင်စွာ ထုတ်ယူနေပါသည်...');
        blobUrl = await generateSpeech(
          text,
          char?.baseVoice || 'Kore',
          voiceSpeed,
          voicePitch,
          voiceMap,
          tone,
          styleInstruction
        );
        usedEngine = sampleFile ? 'Gemini 3.1 Style-Cloned AI Speech' : 'Gemini 3.1 AI Speech';
      }

      if (isMounted.current) {
        setAudioUrl(blobUrl);
        setLastUsedEngine(usedEngine);
      }

      await saveModuleHistory({
        module: 'voiceover',
        title: text.slice(0, 40) || 'Voiceover Audio',
        outputType: 'audio',
        outputData: blobUrl,
        input: { text, character: char?.name || characterId, tone, voiceSpeed, voicePitch, engine: usedEngine, withSampleVoice: !!analyzedProfile },
        extra: { characterId, tone, voiceSpeed, voicePitch }
      });

      const currentUser = auth.currentUser;
      if (currentUser) {
        void logGeneration(
          currentUser.uid,
          currentUser.email || '',
          'voiceover',
          { text, character: char?.name || characterId, tone, voiceSpeed, voicePitch, engine: usedEngine, withSampleVoice: !!analyzedProfile },
          { status: 'success', info: `Voiceover audio generated successfully via ${usedEngine}` }
        ).catch(() => undefined);
      }
    } catch (err: unknown) {
      if (isMounted.current) {
        setError((err as { message?: string })?.message || "Voiceover synthesis failed.");
      }
    } finally {
      if (isMounted.current) {
        setIsProcessing(false);
        setProcessingStage(null);
      }
    }
  };

  const handleFallbackToGemini = async () => {
    if (!text.trim()) return;
    setError(null);
    setFailedVoxcpmError(null);
    setIsProcessing(true);
    setProcessingStage('Gemini 3.1 AI Speech ဖြင့် အသံဖန်တီးနေပါသည်...');
    const char = characters.find(c => c.id === characterId);
    const voiceMap: Record<string, string> = {};
    characters.forEach(c => { voiceMap[c.name] = c.baseVoice; });
    const styleInstruction = analyzedProfile
      ? `${analyzedProfile.prompt} Match the natural human timbre, fast movie recap rhythm, and vocal expressions of the uploaded sample.`
      : '';
    try {
      const blobUrl = await generateSpeech(
        text,
        char?.baseVoice || 'Kore',
        voiceSpeed,
        voicePitch,
        voiceMap,
        tone,
        styleInstruction
      );
      if (isMounted.current) {
        setAudioUrl(blobUrl);
        setLastUsedEngine(sampleFile ? 'Gemini 3.1 Speech (Style Matched)' : 'Gemini 3.1 Flash Speech');
      }
    } catch (err: unknown) {
      if (isMounted.current) {
        setError((err as { message?: string })?.message || "Gemini speech generation failed.");
      }
    } finally {
      if (isMounted.current) {
        setIsProcessing(false);
        setProcessingStage(null);
      }
    }
  };

  const selectedChar = characters.find(c => c.id === characterId);

  return (
    <div className="module-page max-w-5xl mx-auto pb-20 space-y-5">
      {/* Header — quiet context + single status control */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <span className="text-[11px] font-semibold uppercase tracking-widest text-slate-400 dark:text-zinc-500">
            Audio Studio
          </span>
          <h1 className="text-xl font-bold tracking-tight text-slate-900 dark:text-white !mb-0">
            Voiceover Studio
          </h1>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setShowHistory(true)}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-gray-200 dark:border-white/10 bg-white dark:bg-[#0c0c0e] text-xs font-semibold text-slate-700 dark:text-zinc-200 hover:bg-gray-50 dark:hover:bg-white/5 transition-colors"
          >
            <History className="w-3.5 h-3.5 text-slate-400" />
            <span>History</span>
          </button>

          <button
            type="button"
            onClick={() => {
              setInputVoxcpmUrl(getActiveVoxCPMUrl());
              setVoxcpmCheckMsg(null);
              setIsVoxcpmModalOpen(true);
            }}
            className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-xl border text-xs font-semibold transition-colors ${voxcpmOnline
              ? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/25'
              : 'bg-white dark:bg-[#0c0c0e] text-slate-600 dark:text-zinc-300 border-gray-200 dark:border-white/10 hover:border-indigo-500/40'
              }`}
            title="VoxCPM Colab GPU Server Settings"
          >
            <span className={`w-2 h-2 rounded-full ${voxcpmOnline ? 'bg-emerald-500' : 'bg-zinc-400'}`} />
            <span>{voxcpmOnline ? `VoxCPM Online${voxcpmLatency ? ` · ${voxcpmLatency}ms` : ''}` : 'VoxCPM Offline'}</span>
            <Settings2 className="w-3.5 h-3.5 opacity-60" />
          </button>
        </div>
      </div>

      {/* Main 2-Column Workspace */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
        {/* Left: Script Editor & Generated Output (7 cols) */}
        <div className="lg:col-span-7 space-y-4">
          <section className="rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 p-4 sm:p-5 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <label className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                  Script
                </label>
                <span className="text-[11px] text-slate-400 dark:text-zinc-500 font-mono tabular-nums">
                  {text.length.toLocaleString()} / {MAX_CHARS.toLocaleString()}
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={handlePaste}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-gray-200 dark:border-white/10 text-[11px] font-medium text-slate-600 dark:text-zinc-300 hover:border-indigo-500/50 hover:text-indigo-500 transition-colors"
                >
                  <Clipboard className="w-3 h-3" /> Paste
                </button>
                <button
                  type="button"
                  onClick={handleClear}
                  className="px-2.5 py-1 rounded-lg border border-gray-200 dark:border-white/10 text-[11px] font-medium text-slate-500 dark:text-zinc-400 hover:border-rose-500/40 hover:text-rose-500 transition-colors"
                >
                  Clear
                </button>
              </div>
            </div>

            <textarea
              value={text}
              onChange={(e) => setText(e.target.value.slice(0, MAX_CHARS))}
              placeholder="ဖတ်ကြားလိုသော Movie Recap သို့မဟုတ် Video Script စာသားများကို ရိုက်ထည့်ပါ..."
              className="w-full h-52 lg:h-72 bg-gray-50 dark:bg-black/30 border border-gray-200 dark:border-white/10 rounded-xl p-3.5 text-sm text-slate-900 dark:text-zinc-100 placeholder-slate-400 dark:placeholder-zinc-600 focus:border-indigo-500 focus:outline-none transition-colors resize-y leading-relaxed"
            />
          </section>

          {/* Processing Indicator */}
          {isProcessing && (
            <div className="rounded-2xl bg-white dark:bg-[#0c0c0e] border border-indigo-500/30 p-4 space-y-2.5">
              <div className="flex items-center justify-between text-xs font-semibold text-indigo-500">
                <span className="flex items-center gap-2">
                  <RefreshCw className="w-4 h-4 animate-spin" />
                  <span>{processingStage || 'အသံဖိုင် ဖန်တီးနေပါသည်...'}</span>
                </span>
                {countdown !== null && <span className="font-mono tabular-nums">{countdown}s</span>}
              </div>
              <div className="h-1.5 bg-indigo-500/15 rounded-full overflow-hidden">
                <div className="h-full bg-indigo-600 animate-pulse w-full rounded-full" />
              </div>
            </div>
          )}

          {/* Output Audio Result Card */}
          {audioUrl && !isProcessing && (
            <div className="rounded-2xl bg-white dark:bg-[#0c0c0e] border border-emerald-500/30 p-4 flex flex-wrap items-center justify-between gap-4">
              <div className="flex items-center gap-3 min-w-0">
                <button
                  type="button"
                  onClick={togglePlayback}
                  className={`w-11 h-11 rounded-full flex items-center justify-center transition-colors shrink-0 ${isPlaying
                    ? 'bg-rose-500 text-white'
                    : 'bg-emerald-600 hover:bg-emerald-500 text-white'
                    }`}
                  aria-label={isPlaying ? 'Stop playback' : 'Play generated audio'}
                >
                  {isPlaying ? <Square className="w-4 h-4 fill-current" /> : <Play className="w-4 h-4 fill-current ml-0.5" />}
                </button>
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <h4 className="text-sm font-semibold text-slate-900 dark:text-white !mb-0">
                      အသံဖိုင် အဆင်သင့်ဖြစ်ပါပြီ
                    </h4>
                    <span className="text-[10px] font-semibold px-2 py-0.5 rounded-full bg-emerald-500/10 text-emerald-600 dark:text-emerald-400">
                      {lastUsedEngine}
                    </span>
                  </div>
                  <p className="text-xs text-slate-500 dark:text-zinc-400 mt-0.5 !mb-0">
                    {selectedChar?.name} · {NARRATION_TONES.find(t => t.id === tone)?.name}
                  </p>
                </div>
              </div>
              <div className="flex items-center gap-2">
                <a
                  href={audioUrl}
                  download="recap_voiceover.wav"
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 bg-emerald-600 hover:bg-emerald-500 text-white rounded-xl text-xs font-semibold transition-colors"
                >
                  <Download className="w-3.5 h-3.5" />
                  <span>Download WAV</span>
                </a>
                <button
                  type="button"
                  onClick={() => setAudioUrl(null)}
                  className="p-2 text-slate-400 hover:text-rose-500 rounded-lg hover:bg-gray-100 dark:hover:bg-white/5 transition-colors"
                  title="Dismiss"
                >
                  <Trash2 className="w-4 h-4" />
                </button>
              </div>
            </div>
          )}

          {/* Error / Fallback Recovery */}
          {(error || failedVoxcpmError) && (
            <div className="rounded-2xl bg-rose-500/5 border border-rose-500/20 p-4 space-y-3">
              <div className="flex items-center gap-2 text-rose-500 font-semibold text-xs">
                <AlertCircle className="w-4 h-4 shrink-0" />
                <span>အသံဖန်တီးမှု သတိပေးချက်</span>
              </div>
              <p className="text-rose-600 dark:text-rose-300 text-xs leading-relaxed !mb-0">
                {failedVoxcpmError || (
                  error?.includes('Failed to fetch')
                    ? 'VoxCPM Colab GPU သို့ ချိတ်ဆက်၍မရပါ (ngrok Tunnel သက်တမ်းကုန်ခြင်း သို့မဟုတ် Offline ဖြစ်နေပါသည်)။ URL အသစ် စစ်ဆေးပေးပါ။'
                    : error
                )}
              </p>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    setInputVoxcpmUrl(getActiveVoxCPMUrl());
                    setVoxcpmCheckMsg(null);
                    setIsVoxcpmModalOpen(true);
                  }}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/15 text-slate-700 dark:text-zinc-200 rounded-lg text-xs font-semibold hover:border-emerald-500/50 transition-colors"
                >
                  <Server className="w-3.5 h-3.5 text-emerald-500" />
                  <span>GPU URL စစ်ဆေးမည်</span>
                </button>
                <button
                  type="button"
                  onClick={handleFallbackToGemini}
                  disabled={isProcessing}
                  className="inline-flex items-center gap-1.5 px-3.5 py-1.5 bg-indigo-600 hover:bg-indigo-500 text-white rounded-lg text-xs font-semibold transition-colors"
                >
                  <Sparkles className="w-3.5 h-3.5" />
                  <span>Gemini 3.1 ဖြင့် ထုတ်ယူမည်</span>
                </button>
              </div>
            </div>
          )}
        </div>

        {/* Right: Clean Grouped Studio Controls (5 cols) */}
        <aside className="lg:col-span-5 rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 divide-y divide-gray-200/80 dark:divide-white/10">
          {/* 1. Engine */}
          <div className="p-4 space-y-2.5">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                Engine
              </span>
              <span className="text-[11px] text-slate-500 dark:text-zinc-400">
                {selectedEngine === 'voxcpm'
                  ? (voxcpmOnline ? 'VoxCPM2 48kHz Active' : 'VoxCPM2 Offline')
                  : selectedEngine === 'gemini'
                    ? 'Gemini 3.1 Speech'
                    : (voxcpmOnline ? 'Auto · VoxCPM2 GPU' : 'Auto · Gemini 3.1')}
              </span>
            </div>
            <div className="grid grid-cols-3 gap-1 p-1 rounded-xl bg-gray-100 dark:bg-black/30 border border-gray-200/80 dark:border-white/10">
              <button
                type="button"
                onClick={() => { setSelectedEngine('auto'); setError(null); }}
                className={`py-1.5 px-2 rounded-lg text-xs font-semibold transition-colors ${selectedEngine === 'auto'
                  ? 'bg-white dark:bg-zinc-800 text-indigo-600 dark:text-white shadow-sm'
                  : 'text-slate-500 dark:text-zinc-400 hover:text-slate-900 dark:hover:text-white'
                  }`}
              >
                Auto
              </button>
              <button
                type="button"
                onClick={() => {
                  setSelectedEngine('voxcpm');
                  setError(null);
                  if (!voxcpmOnline) {
                    setInputVoxcpmUrl(getActiveVoxCPMUrl());
                    setVoxcpmCheckMsg(null);
                    setIsVoxcpmModalOpen(true);
                  }
                }}
                className={`py-1.5 px-2 rounded-lg text-xs font-semibold transition-colors flex items-center justify-center gap-1.5 ${selectedEngine === 'voxcpm'
                  ? 'bg-indigo-600 text-white shadow-sm'
                  : 'text-slate-500 dark:text-zinc-400 hover:text-slate-900 dark:hover:text-white'
                  }`}
              >
                <span className={`w-1.5 h-1.5 rounded-full ${voxcpmOnline ? 'bg-emerald-400' : 'bg-zinc-400'}`} />
                VoxCPM
              </button>
              <button
                type="button"
                onClick={() => { setSelectedEngine('gemini'); setError(null); }}
                className={`py-1.5 px-2 rounded-lg text-xs font-semibold transition-colors ${selectedEngine === 'gemini'
                  ? 'bg-indigo-600 text-white shadow-sm'
                  : 'text-slate-500 dark:text-zinc-400 hover:text-slate-900 dark:hover:text-white'
                  }`}
              >
                Gemini 3.1
              </button>
            </div>
          </div>

          {/* 2. Voice & Tone */}
          <div className="p-4 space-y-3">
            <div className="space-y-1.5">
              <label className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400 block">
                Voice Character
              </label>
              <div className="relative z-30" ref={dropdownRef}>
                <button
                  type="button"
                  onClick={() => setIsDropdownOpen(!isDropdownOpen)}
                  className="w-full flex items-center justify-between gap-2 px-3 py-2.5 bg-gray-50 dark:bg-black/30 border border-gray-200 dark:border-white/10 rounded-xl hover:border-indigo-500/60 transition-colors text-left"
                >
                  <div className="min-w-0">
                    <div className="text-xs font-bold text-slate-900 dark:text-white truncate">
                      {selectedChar?.name}
                    </div>
                    <div className="text-[11px] text-slate-500 dark:text-zinc-400 truncate">
                      {selectedChar?.desc}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={(e) => selectedChar && handlePreviewVoice(e, selectedChar.id)}
                    className="px-2.5 py-1 rounded-lg bg-indigo-500/10 text-indigo-600 dark:text-indigo-400 hover:bg-indigo-600 hover:text-white transition-colors text-[11px] font-semibold inline-flex items-center gap-1 shrink-0"
                  >
                    {isPreviewing === selectedChar?.id ? <Square className="w-3 h-3 fill-current" /> : <Play className="w-3 h-3 fill-current" />}
                    <span>နားဆင်</span>
                  </button>
                </button>

                {isDropdownOpen && (
                  <div className="absolute left-0 right-0 mt-1.5 bg-white dark:bg-zinc-900 border border-gray-200 dark:border-white/15 rounded-xl shadow-2xl overflow-hidden z-50 p-1.5 space-y-1 max-h-60 overflow-y-auto">
                    {characters.map((char) => (
                      <div
                        key={char.id}
                        onClick={() => { setCharacterId(char.id); setIsDropdownOpen(false); }}
                        className={`flex items-center justify-between p-2 rounded-lg transition-colors cursor-pointer ${characterId === char.id
                          ? 'bg-indigo-500/10 text-indigo-600 dark:text-indigo-300'
                          : 'hover:bg-gray-100 dark:hover:bg-white/5'
                          }`}
                      >
                        <div className="min-w-0 pr-2">
                          <div className="text-xs font-semibold text-slate-900 dark:text-white truncate">
                            {char.name} · {char.desc}
                          </div>
                          <div className="text-[10px] text-slate-500 dark:text-zinc-400 truncate">{char.bio}</div>
                        </div>
                        <button
                          type="button"
                          onClick={(e) => handlePreviewVoice(e, char.id)}
                          className="p-1.5 rounded-md border border-gray-200 dark:border-white/10 text-slate-500 dark:text-zinc-400 hover:bg-indigo-600 hover:text-white transition-colors shrink-0"
                        >
                          {isPreviewing === char.id ? <Square className="w-3 h-3 fill-current text-rose-500" /> : <Play className="w-3 h-3 fill-current" />}
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>

            <div className="space-y-1.5">
              <label className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400 block">
                Narration Tone
              </label>
              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-2 gap-1.5">
                {NARRATION_TONES.map((t) => (
                  <button
                    key={t.id}
                    onClick={() => setTone(t.id)}
                    type="button"
                    className={`py-2 px-2.5 rounded-lg border text-center transition-colors text-xs font-medium ${tone === t.id
                      ? 'bg-indigo-600 text-white border-indigo-600 font-semibold'
                      : 'border-gray-200 dark:border-white/10 text-slate-700 dark:text-zinc-300 hover:border-indigo-500/40 bg-gray-50 dark:bg-black/20'
                      }`}
                  >
                    {t.name}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {/* 3. Voice Clone (Optional) */}
          <div className="p-4 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                Voice Clone (Optional)
              </span>
              {analyzedProfile && (
                <button
                  type="button"
                  onClick={handleClearSample}
                  className="text-[11px] font-medium text-rose-500 hover:underline inline-flex items-center gap-1"
                >
                  <Trash2 className="w-3 h-3" />
                  <span>ဖယ်ရှားမည်</span>
                </button>
              )}
            </div>

            {!analyzedProfile ? (
              <div className="grid grid-cols-2 gap-2">
                <label className="flex items-center justify-center gap-1.5 py-2 px-2.5 rounded-lg border border-gray-200 dark:border-white/10 hover:border-indigo-500/50 bg-gray-50 dark:bg-black/20 cursor-pointer transition-colors">
                  <Upload className="w-3.5 h-3.5 text-indigo-500" />
                  <span className="text-xs font-medium text-slate-700 dark:text-zinc-300">Sample တင်မည်</span>
                  <input
                    type="file"
                    accept="audio/*,.mp3,.wav,.m4a,.ogg,.webm"
                    onChange={(e) => e.target.files?.[0] && handleSampleFileUpload(e.target.files[0])}
                    className="hidden"
                  />
                </label>

                <button
                  type="button"
                  onClick={isRecording ? handleStopMicRecord : handleMicRecord}
                  className={`flex items-center justify-center gap-1.5 py-2 px-2.5 rounded-lg border transition-colors ${isRecording
                    ? 'border-rose-500 bg-rose-500/10 text-rose-500'
                    : 'border-gray-200 dark:border-white/10 bg-gray-50 dark:bg-black/20 hover:border-indigo-500/50 text-slate-700 dark:text-zinc-300'
                    }`}
                >
                  <Mic className={`w-3.5 h-3.5 ${isRecording ? 'text-rose-500' : 'text-indigo-500'}`} />
                  <span className="text-xs font-medium">{isRecording ? 'ရပ်မည်' : 'Mic ဖြင့်သွင်း'}</span>
                </button>
              </div>
            ) : (
              <div className="p-2.5 bg-emerald-500/10 border border-emerald-500/25 rounded-xl flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 min-w-0">
                  <CheckCircle2 className="w-4 h-4 text-emerald-500 shrink-0" />
                  <span className="text-xs font-semibold text-emerald-600 dark:text-emerald-400 truncate">
                    {sampleFile?.name || 'Voice Sample'}
                  </span>
                </div>
                {sampleAudioUrl && (
                  <audio controls src={sampleAudioUrl} className="h-7 w-28 shrink-0" />
                )}
              </div>
            )}

            {sampleStatus && (
              <p className="text-[11px] text-indigo-500 dark:text-indigo-400 font-medium !mb-0">
                {sampleStatus}
              </p>
            )}
          </div>

          {/* 4. Delivery & Action */}
          <div className="p-4 space-y-4">
            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <div className="flex justify-between text-xs font-medium text-slate-600 dark:text-zinc-300">
                  <span>Speed</span>
                  <span className="text-indigo-500 font-mono tabular-nums">
                    {voiceSpeed > 0 ? `+${voiceSpeed}%` : `${voiceSpeed}%`}
                  </span>
                </div>
                <input
                  type="range" min="-50" max="50" step="5" value={voiceSpeed}
                  onChange={(e) => setVoiceSpeed(parseInt(e.target.value))}
                  className="w-full h-1.5 bg-gray-200 dark:bg-white/10 rounded-full appearance-none cursor-pointer accent-indigo-600"
                />
              </div>
              <div className="space-y-1.5">
                <div className="flex justify-between text-xs font-medium text-slate-600 dark:text-zinc-300">
                  <span>Pitch</span>
                  <span className="text-indigo-500 font-mono tabular-nums">
                    {voicePitch > 0 ? `+${voicePitch}%` : `${voicePitch}%`}
                  </span>
                </div>
                <input
                  type="range" min="-50" max="50" step="5" value={voicePitch}
                  onChange={(e) => setVoicePitch(parseInt(e.target.value))}
                  className="w-full h-1.5 bg-gray-200 dark:bg-white/10 rounded-full appearance-none cursor-pointer accent-indigo-600"
                />
              </div>
            </div>

            <button
              type="button"
              onClick={handleGenerate}
              disabled={isProcessing}
              className={`w-full py-3 rounded-xl text-xs font-bold tracking-wide transition-colors flex items-center justify-center gap-2 ${isProcessing
                ? 'bg-gray-200 dark:bg-zinc-800 text-slate-500 cursor-not-allowed'
                : 'bg-indigo-600 hover:bg-indigo-500 text-white shadow-sm'
                }`}
            >
              {isProcessing ? (
                <>
                  <RefreshCw className="w-4 h-4 animate-spin" />
                  <span>အသံဖန်တီးနေပါသည်...</span>
                </>
              ) : (
                <>
                  <Volume2 className="w-4 h-4" />
                  <span>
                    {selectedEngine === 'voxcpm'
                      ? `Generate with VoxCPM2 (${CREDIT_COSTS[ContentType.VOICEOVER]} Credits)`
                      : selectedEngine === 'gemini'
                        ? `Generate with Gemini (${CREDIT_COSTS[ContentType.VOICEOVER]} Credits)`
                        : `Generate Voiceover (${CREDIT_COSTS[ContentType.VOICEOVER]} Credits)`}
                  </span>
                </>
              )}
            </button>
          </div>
        </aside>
      </div>

      {/* VoxCPM Colab GPU Connection Modal */}
      {isVoxcpmModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm">
          <div className="relative w-full max-w-lg bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 rounded-2xl shadow-2xl p-5 space-y-4">
            <div className="flex items-center justify-between border-b border-gray-200 dark:border-white/10 pb-3">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-xl bg-indigo-500/10 text-indigo-500">
                  <Server className="w-4 h-4" />
                </div>
                <div>
                  <h3 className="text-sm font-bold text-slate-900 dark:text-white !mb-0">
                    VoxCPM2 GPU Connection
                  </h3>
                  <p className="text-[11px] text-slate-500 dark:text-zinc-400 !mb-0">OpenBMB 48kHz Studio Voice Engine</p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setIsVoxcpmModalOpen(false)}
                className="p-1.5 rounded-lg text-slate-400 hover:text-slate-600 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-white/5 transition-colors"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className={`p-3 rounded-xl border flex items-center justify-between ${voxcpmOnline
              ? 'bg-emerald-500/10 border-emerald-500/25 text-emerald-600 dark:text-emerald-400'
              : 'bg-gray-50 dark:bg-white/[0.02] border-gray-200 dark:border-white/10 text-slate-600 dark:text-zinc-300'
              }`}>
              <div className="flex items-center gap-2.5 min-w-0">
                <span className={`w-2.5 h-2.5 rounded-full shrink-0 ${voxcpmOnline ? 'bg-emerald-500' : 'bg-zinc-400'}`} />
                <div className="min-w-0">
                  <div className="text-xs font-semibold truncate">
                    {voxcpmOnline ? 'GPU Server Online' : 'GPU Server Offline'}
                  </div>
                  {voxcpmStatus && (
                    <div className="text-[10px] opacity-80 truncate">
                      {voxcpmStatus.engine} · {voxcpmStatus.device} {voxcpmLatency ? `· ${voxcpmLatency}ms` : ''}
                    </div>
                  )}
                </div>
              </div>
              <button
                type="button"
                onClick={() => handleSaveAndTestVoxCPM(inputVoxcpmUrl || getActiveVoxCPMUrl())}
                disabled={isCheckingVoxcpm}
                className="px-2.5 py-1 text-[11px] font-semibold rounded-lg border border-current hover:bg-current/10 transition-colors inline-flex items-center gap-1 shrink-0"
              >
                <RefreshCw className={`w-3 h-3 ${isCheckingVoxcpm ? 'animate-spin' : ''}`} />
                <span>စစ်ဆေးမည်</span>
              </button>
            </div>

            <div className="space-y-2">
              <label className="block text-xs font-semibold text-slate-700 dark:text-zinc-300">
                Colab / ngrok Endpoint URL
              </label>
              <div className="flex gap-2">
                <input
                  type="url"
                  value={inputVoxcpmUrl}
                  onChange={(e) => setInputVoxcpmUrl(e.target.value)}
                  placeholder="https://....ngrok-free.dev"
                  className="flex-1 px-3 py-2 rounded-xl bg-gray-50 dark:bg-black/30 border border-gray-200 dark:border-white/10 text-xs font-mono text-slate-900 dark:text-white focus:outline-none focus:border-indigo-500"
                />
                <button
                  type="button"
                  onClick={handlePasteClipboardUrl}
                  className="px-3 py-2 rounded-xl border border-gray-200 dark:border-white/10 text-xs font-semibold text-slate-600 dark:text-zinc-300 hover:border-indigo-500/50 transition-colors shrink-0"
                >
                  Paste
                </button>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={handleResetToEnv}
                    className="text-[11px] font-medium text-indigo-500 hover:underline"
                  >
                    Use Default URL
                  </button>
                  <button
                    type="button"
                    onClick={handleClearSavedUrl}
                    className="text-[11px] font-medium text-slate-400 hover:text-rose-500"
                  >
                    Clear Cache
                  </button>
                </div>
                <button
                  type="button"
                  onClick={() => handleSaveAndTestVoxCPM()}
                  disabled={isCheckingVoxcpm}
                  className="px-4 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-60 text-white text-xs font-semibold transition-colors"
                >
                  {isCheckingVoxcpm ? 'Testing...' : 'Save & Connect'}
                </button>
              </div>

              {voxcpmCheckMsg && (
                <div className={`p-2.5 rounded-xl text-xs font-medium ${voxcpmCheckMsg.ok
                  ? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border border-emerald-500/20'
                  : 'bg-rose-500/10 text-rose-600 dark:text-rose-400 border border-rose-500/20'
                  }`}>
                  {voxcpmCheckMsg.text}
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      <ModuleHistoryModal
        isOpen={showHistory}
        onClose={() => setShowHistory(false)}
        module="voiceover"
        moduleTitle="Voiceover Studio"
        onRestore={(rec) => {
          setAudioUrl(rec.outputData);
          if (rec.input && typeof rec.input === 'object') {
            const inp = rec.input as Record<string, unknown>;
            if (inp.text) setText(String(inp.text));
            if (inp.characterId) setCharacterId(String(inp.characterId));
            if (inp.tone) setTone(String(inp.tone));
          }
        }}
      />
    </div>
  );
};

export default Voiceover;
