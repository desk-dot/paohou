"""Optional model setup UI; all offline features remain available without credentials."""
import os
import streamlit as st
from model_client import ModelClient, ModelError

PARATERA_URL = "https://llmapi.paratera.com/v1"


def connection_settings():
    st.caption("先体验离线复盘即可，不需要API。截图识别和自主调查再配置模型。")
    with st.expander("可选：配置模型服务", expanded=False):
        provider = st.selectbox("服务商", ["并行智算云", "自定义兼容服务"], key="provider")
        st.markdown("1. 到[并行智算云模型广场](https://ai.paratera.com/#/lms/model)获取API密钥和模型ID。\n"
                    "2. 截图模型需支持图片输入；调查模型需支持工具调用。\n"
                    "3. 填写后可先测试文本连接，密钥只保留在当前会话。")
        default_url = os.getenv("RUN_BASE_URL", PARATERA_URL if provider == "并行智算云" else "")
        base_url = st.text_input("API Base URL", value=default_url, placeholder="https://服务商地址/v1")
        api_key = st.text_input("API Key", value=os.getenv("RUN_API_KEY", ""), type="password")
        vision = st.text_input("截图识别模型", value=os.getenv("RUN_VISION_MODEL", ""), help="复制平台的模型ID，不是本地权重文件名。")
        review = st.text_input("复盘模型", value=os.getenv("RUN_REVIEW_MODEL", ""), help="必须支持Chat Completions工具调用。")
        st.caption("连接测试会发送一条短文本，可能消耗少量额度；它不代表图片或工具调用能力已验收。")
        if st.button("测试文本连接", key="test_model_connection"):
            try:
                client = ModelClient(base_url, api_key, review or vision)
                with st.spinner("正在测试模型连接…"):
                    message = client.chat([{"role": "user", "content": "仅回答：连接成功"}])
                if not isinstance(message.get("content"), str) or not message["content"].strip():
                    raise ModelError("连接返回了空文本，请核对模型类型后再试。")
                st.success("文本连接成功。接下来用一条已确认记录验证复盘；图片和工具能力需分别验证。")
            except ModelError as exc:
                st.error(str(exc))
        st.caption("配置仅在本次会话保留；也支持RUN_*环境变量。不把密钥写入导出包。")
    return base_url, api_key, vision, review
