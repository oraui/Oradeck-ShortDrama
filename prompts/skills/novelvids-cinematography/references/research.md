# 资料与适用边界

检索和阅读日期：2026-11-27。以下作为设计资料；应用不运行外部 skill 的脚本。主 SKILL.md 是结合本程序状态契约重新编写的规则。

- [AustinZ21/cinematic-skills / shot-director](https://github.com/AustinZ21/cinematic-skills/tree/main/skills/shot-director)（MIT）：有动机的一条主运镜、起终点/速度/保持项、全序列方向与空间。
- [svenkatreddy/universal-video-skills](https://github.com/svenkatreddy/universal-video-skills)（MIT）：cinematic-direction、character-consistency、video-qa 的实际边界画面对比。
- [stopbye/short-video-director](https://github.com/stopbye/short-video-director)（MIT）：camera-grammar 的连续长镜头、姿态/视线/道具继承。
- [IDEA-Research/DWPose](https://github.com/IDEA-Research/DWPose/tree/onnx)（Apache-2.0）：可检测实际关键点，需要额外权重与运行环境；单独关键点不能确认故事人物身份、手持道具和生成器是否遵从。当前使用配置的多模态助手检查采样画面，不宣称已安装 DWPose。

模型限制：图像参考不等于精确首帧控制；不支持首尾帧的模型不能伪装成支持。连续生成依赖实际成片尾帧，必要时串行等待。视觉抽检与 FFmpeg 静帧检测只能提示风险，不能保证逐帧无误。不自动重拍、补帧或替换用户视频。
