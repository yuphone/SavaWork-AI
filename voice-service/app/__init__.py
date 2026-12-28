"""随应AI SavaWork 语音识别独立服务包。

职责：faster-whisper 语音转文字，OpenAI 兼容
POST /v1/audio/transcriptions 接口；录音只在内存转写、
不落盘，转写完成即清缓冲。只绑内网地址对外（启动参数
--host 控制），主服务经模型域登记的 asr 类型模型转发调用。
"""
