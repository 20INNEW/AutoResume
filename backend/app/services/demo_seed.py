"""Idempotent realistic Chinese recruitment demo data seeder for /api/dev/seed-demo."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AgentTask,
    Application,
    BossConversation,
    CandidateProfile,
    JobLead,
    LlmUsageLedger,
    MarketInsight,
    ProgressTemplate,
    Resume,
    TaskEvent,
)
from app.llm.budget_guard import calculate_cost_rmb
from app.services.progress_service import (
    build_multi_track_sandbox_widget_html,
    build_standard_progress_data,
)

DEMO_RESUME_BACKEND_ID = "demo-resume-backend-001"
DEMO_RESUME_AI_ID = "demo-resume-ai-002"
DEMO_INSIGHT_ID = "demo-insight-001"


async def seed_demo_data(session: AsyncSession) -> dict[str, Any]:
    """Idempotently populate realistic Chinese job-hunt demo data across all tables."""
    now = datetime.now(timezone.utc)
    already_seeded = (await session.get(Resume, DEMO_RESUME_BACKEND_ID)) is not None
    if already_seeded:
        return {
            "seeded": False,
            "already_exists": True,
            "message": "演示数据已存在，跳过重复写入（幂等）。",
        }

    # 1. Extended Candidate Profile (with realistic fictional PII for local PII preview)
    demo_profile_updates = {
        "full_name": "示例同学",
        "phone": "00000000001",
        "email": "demo@example.invalid",
        "wechat": "demo_contact",
        "id_card": "DEMO_ID",
        "home_address": "示例地址",
        "emergency_phone": "00000000002",
        "student_id": "DEMO_STUDENT",
        "university": "示例大学",
        "major": "计算机科学与技术",
        "degree": "硕士研究生",
        "gpa": "3.86 / 4.0（前 8%）",
        "graduation_date": "2027-06",
        "expected_salary": "30k-42k × 16薪",
        "earliest_start_date": "2周内可到岗",
        "preferred_cities": "北京、上海、杭州、深圳",
    }
    for key, val in demo_profile_updates.items():
        row = await session.get(CandidateProfile, key)
        if row is not None:
            row.value = val

    # Custom learned Q&A
    custom_qa = [
        ("accept_relocation", "是否接受工作城市调剂", "优先北京/上海，核心团队可考虑杭州或深圳"),
        ("github_url", "GitHub / 技术博客主页", "https://example.invalid/demo"),
    ]
    for key, label, val in custom_qa:
        if await session.get(CandidateProfile, key) is None:
            session.add(
                CandidateProfile(
                    key=key,
                    category="custom_qa",
                    label=label,
                    value=val,
                    is_pii=False,
                    pii_placeholder=None,
                )
            )

    # 2. Multi-version Resumes (scrubbed placeholders in raw_text/structured_json)
    resume_backend = Resume(
        id=DEMO_RESUME_BACKEND_ID,
        title="后端研发工程师-高并发与分布式版",
        target_role="后端开发工程师",
        file_path=".runtime/uploads/demo-backend-resume.pdf",
        file_name="示例同学_后端研发_Go_Python.pdf",
        file_type="pdf",
        raw_text=(
            "{{FULL_NAME}} | 手机：{{PHONE}} | 邮箱：{{EMAIL}} | 微信：{{WECHAT}}\n"
            "教育背景：示例大学 计算机科学与技术 硕士（2024.09-2027.06）GPA 3.86/4.0\n"
            "实习经历：某头部电商基础架构部后端研发实习生，负责订单链路高并发重构，峰值 QPS 提升 3.2 倍，P99 延迟下降 42%。\n"
            "核心技能：Go, Python, FastAPI, MySQL, Redis, Kafka, Kubernetes, Docker, gRPC, 分布式事务。"
        ),
        structured_json=json.dumps(
            {
                "target_role": "后端开发工程师",
                "summary": "北航计算机硕士，熟悉 Go/Python 高并发后端服务、分布式缓存与消息队列治理，有百万级 QPS 压测与优化经验。",
                "skills": ["Go", "Python", "FastAPI", "MySQL", "Redis", "Kafka", "Kubernetes", "Docker", "gRPC", "分布式"],
                "experience_years": 2,
                "education": [
                    {"school": "示例大学", "major": "计算机科学与技术", "degree": "硕士", "period": "2024.09 - 2027.06"}
                ],
                "projects": [
                    {"name": "高并发订单削峰与分布式缓存治理", "highlight": "引入本地二级缓存 + Kafka 削峰，峰值 18k QPS 下 P99 延迟从 210ms 降至 68ms"},
                    {"name": "云原生微服务可观测性平台", "highlight": "基于 OpenTelemetry 与 Go 协程池构建链路追踪网关，吞吐提升 2.6x"},
                ],
                "parsed_by": "deepseek-flash",
            },
            ensure_ascii=False,
        ),
        is_default=True,
        created_at=now - timedelta(days=10),
    )

    resume_ai = Resume(
        id=DEMO_RESUME_AI_ID,
        title="AI Agent 应用开发工程师版",
        target_role="AI 应用工程师",
        file_path=".runtime/uploads/demo-ai-agent-resume.pdf",
        file_name="示例同学_AI_Agent_全栈工程.pdf",
        file_type="pdf",
        raw_text=(
            "{{FULL_NAME}} | 手机：{{PHONE}} | 邮箱：{{EMAIL}}\n"
            "专注大模型 Agent 编排、RAG 检索优化、Function Calling 工具执行与成本治理（Context Caching 命中率 84%+）。\n"
            "技能栈：Python, FastAPI, TypeScript, React, DeepSeek API, PyTorch, RAG, Multi-Agent, Playwright/Browser Automation。"
        ),
        structured_json=json.dumps(
            {
                "target_role": "AI 应用工程师",
                "summary": "具备完整多模态 Agent 工程落地经验，擅长上下文缓存优化、工具调用编排与端到端评测体系建设。",
                "skills": ["Python", "FastAPI", "LLM", "Agent", "RAG", "DeepSeek", "TypeScript", "React", "PyTorch", "SQL"],
                "experience_years": 2,
                "education": [
                    {"school": "示例大学", "major": "计算机科学与技术", "degree": "硕士", "period": "2024.09 - 2027.06"}
                ],
                "projects": [
                    {"name": "多模态浏览器执行 Agent 平台", "highlight": "结合语义 DOM 快照与视觉兜底，任务成功率 89%，Token 成本降低 63%"},
                ],
                "parsed_by": "deepseek-flash",
            },
            ensure_ascii=False,
        ),
        is_default=False,
        created_at=now - timedelta(days=6),
    )
    session.add_all([resume_backend, resume_ai])
    await session.flush()

    # 3. Market Insight
    insight = MarketInsight(
        id=DEMO_INSIGHT_ID,
        resume_id=DEMO_RESUME_BACKEND_ID,
        target_role="后端开发 / AI 应用工程师",
        city="北京/上海/杭州/深圳",
        trend_summary_json=json.dumps(
            {
                "target_role": "后端开发 / AI 应用工程师",
                "city": "北京/上海/杭州/深圳",
                "overview": "2026 Q4 头部大厂（字节、美团、腾讯、阿里、米哈游）对具备『扎实后端基本功 + AI 工程实践』的复合候选人溢价明显，面试高频追问系统边界压测与真实线上排障过程。",
                "market_summary": "2026 Q4 头部大厂（字节、美团、腾讯、阿里、米哈游）对具备『扎实后端基本功 + AI 工程实践』的复合候选人溢价明显，面试高频追问系统边界压测与真实线上排障过程。",
                "salary_range": "28k - 52k × 15-16薪",
                "competition_level": "中高（AI + 高并发复合背景稀缺）",
                "hiring_pulse": "高景气（AI 工程化与高并发后端双线扩招）",
                "demand_level": "高景气（AI 工程化与高并发后端双线扩招）",
                "competitiveness_score": 88,
                "salary_bands": {
                    "junior_or_campus": "26k - 38k × 15-16薪",
                    "mid_level": "38k - 58k × 16薪",
                    "senior": "58k - 85k+",
                },
                "hot_skills": [
                    "高并发分布式与稳定性治理",
                    "Agent Tool-Use & Context Caching 成本优化",
                    "Go / Python 异步高性能服务",
                    "Kubernetes 云原生与可观测性",
                    "分布式缓存与 Kafka 削峰幂等",
                ],
                "candidate_matched_skills": ["Go", "Python", "FastAPI", "Redis", "Kafka", "Kubernetes", "Agent"],
                "skill_gaps": ["大规模多机房容灾演练案例", "离线评测集与自动化回归指标"],
                "analysis_mode": "deepseek-flash",
            },
            ensure_ascii=False,
        ),
        resume_suggestions_json=json.dumps(
            [
                {
                    "area": "核心经历强化",
                    "category": "核心经历强化",
                    "priority": "高",
                    "title": "在订单削峰项目中补充故障兜底与数据一致性方案",
                    "suggestion": "面试官常追问缓存穿透/雪崩及 Kafka 消费幂等细节，建议补一句『通过布隆过滤器 + 分布式锁 + 幂等表实现零资损』。",
                    "detail": "面试官常追问缓存穿透/雪崩及 Kafka 消费幂等细节，建议补一句『通过布隆过滤器 + 分布式锁 + 幂等表实现零资损』。",
                    "impact": "显著强化大厂一面/二面系统设计追问防御力",
                },
                {
                    "area": "AI 复合加分项",
                    "category": "AI 复合加分项",
                    "priority": "高",
                    "title": "后端版简历中保留 1 段 Agent 工程化与成本治理亮点",
                    "suggestion": "大厂基础架构团队当前高度看重 LLM 推理网关、前缀缓存命中率优化与异步编排经验，可显著拉开差距。",
                    "detail": "大厂基础架构团队当前高度看重 LLM 推理网关、前缀缓存命中率优化与异步编排经验，可显著拉开差距。",
                    "impact": "匹配薪资上浮 15%-25%",
                },
                {
                    "area": "定制招呼语",
                    "category": "定制招呼语",
                    "priority": "中",
                    "title": "Boss直聘高回复率开场白建议",
                    "suggestion": "您好！北航计算机硕士，有高并发后端（峰值 18k QPS、P99 降 42%）与大模型 Agent 工程落地经验，与贵团队岗位非常匹配，期待发送简历详聊！",
                    "detail": "您好！北航计算机硕士，有高并发后端（峰值 18k QPS、P99 降 42%）与大模型 Agent 工程落地经验，与贵团队岗位非常匹配，期待发送简历详聊！",
                    "impact": "首轮 HR 沟通率提升约 2x",
                },
            ],
            ensure_ascii=False,
        ),
        sources_json=json.dumps(
            [
                {"title": "2026 Q4 互联网大厂研发校招/社招薪资与技能白皮书", "url": "https://jobs.bytedance.com/"},
                {"title": "AI Agent 工程岗位招聘趋势观察（一线城市样本）", "url": "https://careers.deepseek.com/"},
            ],
            ensure_ascii=False,
        ),
        created_at=now - timedelta(days=1),
    )
    session.add(insight)

    # 4. Job Leads (Boss + Auto-discovered Portals)
    leads_data = [
        {
            "id": "demo-lead-001",
            "channel": "boss",
            "company_name": "字节跳动",
            "company_domain": "jobs.bytedance.com",
            "industry": "互联网",
            "job_title": "AI 平台后端研发工程师（Seed 基础设施）",
            "city": "北京",
            "salary_range": "35k-55k·15薪",
            "job_url": "https://www.zhipin.com/job_detail/demo-bytedance-ai-001.html",
            "jd_text": "负责大模型多模态 Agent 调度平台与高并发后端服务开发，熟悉 Go/Python/Kafka/Redis。",
            "match_score": 94.5,
            "match_reasons": ["核心技能命中：Go, Python, Kafka, Redis, Agent", "团队业务与候选人分布式及 AI 工程经历高度重合", "HR 今日活跃"],
            "custom_greeting": "您好！北航计算机硕士，有高并发 Go/Python 后端与多模态 Agent 工程落地经验（P99 降 42%），非常期待加入 Seed 基础设施团队，方便发份简历吗？",
            "recommended_resume_id": DEMO_RESUME_AI_ID,
            "approval_status": "discovered",
        },
        {
            "id": "demo-lead-002",
            "channel": "boss",
            "company_name": "小红书",
            "company_domain": "job.xiaohongshu.com",
            "industry": "互联网",
            "job_title": "社区后端开发工程师（高并发核心链路）",
            "city": "上海",
            "salary_range": "32k-50k·16薪",
            "job_url": "https://www.zhipin.com/job_detail/demo-xhs-002.html",
            "jd_text": "负责小红书主站 Feed 流与互动系统高并发稳定性治理，熟悉 Go/Java、Redis、MySQL。",
            "match_score": 91.0,
            "match_reasons": ["核心技能命中：Go, Redis, MySQL, 高并发", "订单削峰经验可直接迁移至社区高并发链路"],
            "custom_greeting": "您好！看到贵司在招社区核心链路后端，我曾主导 18k QPS 峰值削峰与二级缓存重构（P99 降至 68ms），很匹配岗位需求，期待沟通！",
            "recommended_resume_id": DEMO_RESUME_BACKEND_ID,
            "approval_status": "discovered",
        },
        {
            "id": "demo-lead-003",
            "channel": "boss",
            "company_name": "宇树科技",
            "company_domain": "careers.unitree.com",
            "industry": "人工智能",
            "job_title": "具身智能云端平台开发工程师",
            "city": "杭州",
            "salary_range": "30k-48k·15薪",
            "job_url": "https://www.zhipin.com/job_detail/demo-unitree-003.html",
            "jd_text": "构建机器人遥操作与多模态数据回流云平台，熟悉 Python/FastAPI/gRPC/Kubernetes。",
            "match_score": 89.0,
            "match_reasons": ["核心技能命中：Python, FastAPI, gRPC, Kubernetes", "前沿具身智能高成长赛道"],
            "custom_greeting": "您好！非常看好宇树在具身智能方向的突破，我擅长 Python/FastAPI/gRPC 云原生架构与 AI 平台研发，期待进一步了解岗位！",
            "recommended_resume_id": DEMO_RESUME_AI_ID,
            "approval_status": "discovered",
        },
        {
            "id": "demo-lead-004",
            "channel": "portal",
            "company_name": "字节跳动",
            "company_domain": "jobs.bytedance.com",
            "industry": "互联网",
            "job_title": "后端研发工程师（抖音电商）",
            "city": "北京/上海",
            "salary_range": "30k-45k·15薪",
            "job_url": "https://jobs.bytedance.com/campus/position/729001",
            "jd_text": "抖音电商交易核心链路研发，Go/Python 高并发微服务与稳定性建设。",
            "match_score": 93.0,
            "match_reasons": ["全网自动发现官网热招", "电商订单链路经历直接对口"],
            "custom_greeting": "已通过官网网申投递",
            "recommended_resume_id": DEMO_RESUME_BACKEND_ID,
            "approval_status": "applied",
        },
        {
            "id": "demo-lead-005",
            "channel": "portal",
            "company_name": "美团",
            "company_domain": "zhaopin.meituan.com",
            "industry": "互联网",
            "job_title": "后端开发工程师（到店核心业务）",
            "city": "北京",
            "salary_range": "28k-42k·15.5薪",
            "job_url": "https://zhaopin.meituan.com/web/position/detail?jobUnionId=demo-mt-005",
            "jd_text": "负责本地生活核心交易系统与风控中台研发。",
            "match_score": 88.5,
            "match_reasons": ["官网直投通道开放", "分布式缓存与高可用经验匹配"],
            "custom_greeting": "已通过美团官网投递",
            "recommended_resume_id": DEMO_RESUME_BACKEND_ID,
            "approval_status": "applied",
        },
        {
            "id": "demo-lead-006",
            "channel": "portal",
            "company_name": "米哈游",
            "company_domain": "jobs.mihoyo.com",
            "industry": "游戏",
            "job_title": "游戏后端与 AI 创作工具平台工程师",
            "city": "上海",
            "salary_range": "32k-48k·16薪",
            "job_url": "https://jobs.mihoyo.com/#/campus/position/demo-mhy-006",
            "jd_text": "参与全球同服后端架构及内部多模态 AI 创作管线研发。",
            "match_score": 92.0,
            "match_reasons": ["游戏 + AI 工程复合方向极佳契合", "双轨技术 + 制作组直面通道"],
            "custom_greeting": "已通过米哈游官网投递",
            "recommended_resume_id": DEMO_RESUME_AI_ID,
            "approval_status": "applied",
        },
        {
            "id": "demo-lead-007",
            "channel": "portal",
            "company_name": "蔚来汽车",
            "company_domain": "nio.jobs.feishu.cn",
            "industry": "智能汽车",
            "job_title": "NOMI 智能座舱云端 Agent 工程师",
            "city": "上海/北京",
            "salary_range": "28k-44k·15薪",
            "job_url": "https://nio.jobs.feishu.cn/campus/position/demo-nio-007",
            "jd_text": "负责车载语音大模型 Agent 云端服务编排与低延迟语音工具调用。",
            "match_score": 86.5,
            "match_reasons": ["飞书招聘官网自动发现", "Agent 编排与 FastAPI 经验高度匹配"],
            "custom_greeting": "待批量网申投递",
            "recommended_resume_id": DEMO_RESUME_AI_ID,
            "approval_status": "discovered",
        },
        {
            "id": "demo-lead-008",
            "channel": "portal",
            "company_name": "阿里云",
            "company_domain": "talent.alibaba.com",
            "industry": "云计算",
            "job_title": "云原生后端开发工程师（通义灵码/百炼）",
            "city": "杭州",
            "salary_range": "30k-48k·16薪",
            "job_url": "https://talent.alibaba.com/campus/position-detail?positionId=demo-ali-008",
            "jd_text": "负责大模型 API 网关、推理弹性调度与云原生开发工具后端。",
            "match_score": 90.5,
            "match_reasons": ["云计算 + 大模型推理网关方向对口", "Kubernetes & Go 技能匹配"],
            "recommended_resume_id": DEMO_RESUME_BACKEND_ID,
            "custom_greeting": "待一键发起官网自动填表",
            "approval_status": "approved",
        },
    ]

    for idx, item in enumerate(leads_data):
        session.add(
            JobLead(
                id=item["id"],
                channel=item["channel"],
                company_name=item["company_name"],
                company_domain=item["company_domain"],
                industry=item["industry"],
                job_title=item["job_title"],
                city=item["city"],
                salary_range=item["salary_range"],
                job_url=item["job_url"],
                jd_text=item["jd_text"],
                match_score=item["match_score"],
                match_reasons_json=json.dumps(item["match_reasons"], ensure_ascii=False),
                custom_greeting=item["custom_greeting"],
                recommended_resume_id=item["recommended_resume_id"],
                approval_status=item["approval_status"],
                discovered_at=now - timedelta(days=max(1, 8 - idx)),
            )
        )
    await session.flush()

    # 5. Cached Sandbox HTML Progress Templates (#1 ByteDance Multi-Volunteer, #2 miHoYo Dual-Track)
    tpl_bytedance = ProgressTemplate(
        company_domain="jobs.bytedance.com",
        company_name="字节跳动",
        render_mode="sandbox_html",
        widget_html=build_multi_track_sandbox_widget_html("字节跳动", accent_color="#2563eb"),
        data_schema_json=json.dumps({"layout": "multi_volunteer_parallel"}, ensure_ascii=False),
        version=2,
        created_at=now - timedelta(days=5),
    )
    tpl_mihoyo = ProgressTemplate(
        company_domain="jobs.mihoyo.com",
        company_name="米哈游",
        render_mode="sandbox_html",
        widget_html=build_multi_track_sandbox_widget_html("米哈游", accent_color="#7c3aed"),
        data_schema_json=json.dumps({"layout": "dual_track_tech_and_studio"}, ensure_ascii=False),
        version=1,
        created_at=now - timedelta(days=3),
    )
    session.add_all([tpl_bytedance, tpl_mihoyo])

    # 6. Applications (mix of Sandbox HTML dynamic widgets & StandardPipeline)
    bytedance_progress = {
        "is_complex_layout": True,
        "company_name": "字节跳动",
        "layout_label": "双志愿并行动态进度",
        "summary": "第一志愿推进至业务二面，第二志愿保底锁定中",
        "stage_normalized": "interview_2",
        "stage_raw_label": "第一志愿·业务二面已约",
        "updated_at": now.strftime("%Y-%m-%d %H:%M"),
        "tracks": [
            {
                "name": "第一志愿 · 抖音电商后端研发",
                "title": "第一志愿 · 抖音电商后端研发",
                "subtitle": "北京 · 正式批 · 面试官已确认时间",
                "status": "current",
                "badge": "业务二面（周四 15:00）",
                "steps": [
                    {"key": "apply", "label": "网申", "status": "completed", "timestamp": "12-03"},
                    {"key": "screen", "label": "初筛", "status": "completed", "timestamp": "12-05"},
                    {"key": "test", "label": "机试", "status": "completed", "timestamp": "12-07"},
                    {"key": "i1", "label": "一面", "status": "completed", "timestamp": "12-10"},
                    {"key": "i2", "label": "二面", "status": "current", "timestamp": "12-16"},
                    {"key": "hr", "label": "HR面", "status": "pending", "timestamp": ""},
                ],
                "chips": ["机试 AK (3/3)", "一面评价：强通过", "飞书视频面试"],
            },
            {
                "name": "第二志愿 · Seed AI 基础设施",
                "title": "第二志愿 · Seed AI 基础设施",
                "subtitle": "北京 · 平行志愿池自动流转",
                "status": "pending",
                "badge": "简历初筛通过 · 候补中",
                "steps": [
                    {"key": "apply", "label": "投递", "status": "completed", "timestamp": "12-03"},
                    {"key": "screen", "label": "初筛", "status": "completed", "timestamp": "12-06"},
                    {"key": "i1", "label": "一面", "status": "pending", "timestamp": "待调度"},
                    {"key": "hr", "label": "终面", "status": "pending", "timestamp": ""},
                ],
                "chips": ["受第一志愿流程锁定", "若释放可直通一面"],
            },
        ],
    }

    mihoyo_progress = {
        "is_complex_layout": True,
        "company_name": "米哈游",
        "layout_label": "双轨技术笔试 + 制作组直面矩阵",
        "summary": "技术测评高分通过，待预约制作组二面",
        "stage_normalized": "interview_1",
        "stage_raw_label": "技术一面通过 · 双轨测评完成",
        "updated_at": now.strftime("%Y-%m-%d %H:%M"),
        "tracks": [
            {
                "name": "轨道 A · 工程研发与架构考察",
                "title": "轨道 A · 工程研发与架构考察",
                "subtitle": "上海 · 服务端架构组",
                "status": "current",
                "badge": "一面通过 · 排期二面",
                "steps": [
                    {"key": "apply", "label": "投递", "status": "completed", "timestamp": "12-04"},
                    {"key": "code", "label": "算法笔试", "status": "completed", "timestamp": "12-08"},
                    {"key": "i1", "label": "技术一面", "status": "completed", "timestamp": "12-12"},
                    {"key": "i2", "label": "架构二面", "status": "current", "timestamp": "待约"},
                    {"key": "offer", "label": "录用", "status": "pending", "timestamp": ""},
                ],
                "chips": ["算法题 92/100", "Go/C++ 并发场景加分"],
            },
            {
                "name": "轨道 B · 文化契合与 AI 作品评估",
                "title": "轨道 B · 文化契合与 AI 作品评估",
                "subtitle": "游戏热爱度 + 内部创作管线 Demo 评审",
                "status": "completed",
                "badge": "评估通过",
                "steps": [
                    {"key": "quiz", "label": "文化问卷", "status": "completed", "timestamp": "12-06"},
                    {"key": "demo", "label": "作品集审阅", "status": "completed", "timestamp": "12-11"},
                    {"key": "hr", "label": "制作人面", "status": "pending", "timestamp": ""},
                ],
                "chips": ["Agent 作品获评审推荐"],
            },
        ],
    }

    apps_rows = [
        Application(
            id="demo-app-bytedance",
            job_lead_id="demo-lead-004",
            channel="portal",
            company_name="字节跳动",
            company_domain="jobs.bytedance.com",
            industry="互联网",
            job_title="后端研发工程师（抖音电商）",
            city="北京",
            salary_range="30k-45k·15薪",
            portal_url="https://jobs.bytedance.com/campus/position/729001",
            progress_url="https://jobs.bytedance.com/campus/m/application",
            resume_id=DEMO_RESUME_BACKEND_ID,
            stage_normalized="interview_2",
            stage_raw_label="第一志愿·业务二面已约",
            progress_data_json=json.dumps(bytedance_progress, ensure_ascii=False),
            last_dom_hash="sha256:bd9f12a8e01c77f2",
            applied_at=now - timedelta(days=11),
            last_scanned_at=now - timedelta(hours=2),
            updated_at=now - timedelta(minutes=5),
        ),
        Application(
            id="demo-app-mihoyo",
            job_lead_id="demo-lead-006",
            channel="portal",
            company_name="米哈游",
            company_domain="jobs.mihoyo.com",
            industry="游戏",
            job_title="游戏后端与 AI 创作工具平台工程师",
            city="上海",
            salary_range="32k-48k·16薪",
            portal_url="https://jobs.mihoyo.com/#/campus/position/demo-mhy-006",
            progress_url="https://jobs.mihoyo.com/#/campus/application",
            resume_id=DEMO_RESUME_AI_ID,
            stage_normalized="interview_1",
            stage_raw_label="技术一面通过 · 双轨测评完成",
            progress_data_json=json.dumps(mihoyo_progress, ensure_ascii=False),
            last_dom_hash="sha256:mh7781c3a50022e1",
            applied_at=now - timedelta(days=10),
            last_scanned_at=now - timedelta(hours=3),
            updated_at=now - timedelta(minutes=10),
        ),
        Application(
            id="demo-app-meituan",
            job_lead_id="demo-lead-005",
            channel="portal",
            company_name="美团",
            company_domain="zhaopin.meituan.com",
            industry="互联网",
            job_title="后端开发工程师（到店核心业务）",
            city="北京",
            salary_range="28k-42k·15.5薪",
            portal_url="https://zhaopin.meituan.com/web/position/detail?jobUnionId=demo-mt-005",
            progress_url="https://zhaopin.meituan.com/web/user/progress",
            resume_id=DEMO_RESUME_BACKEND_ID,
            stage_normalized="interview_2",
            stage_raw_label="业务二面评估中",
            progress_data_json=json.dumps(
                build_standard_progress_data(
                    stage_normalized="interview_2",
                    stage_raw_label="业务二面评估中",
                    note="已完成一面、二面，预计 3 个工作日内通知 HR 面。",
                ),
                ensure_ascii=False,
            ),
            last_dom_hash="sha256:mt2200a4bc9110ef",
            needs_submit_confirm=False,
            applied_at=now - timedelta(days=9),
            last_scanned_at=now - timedelta(hours=4),
            updated_at=now - timedelta(hours=2),
        ),
        Application(
            id="demo-app-tencent",
            channel="portal",
            company_name="腾讯",
            company_domain="careers.tencent.com",
            industry="互联网",
            job_title="后台开发工程师（微信/混元AI）",
            city="深圳",
            salary_range="30k-46k·16薪",
            portal_url="https://careers.tencent.com/jobdesc.html?postId=demo-tx",
            progress_url="https://join.qq.com/my_progress.html",
            resume_id=DEMO_RESUME_BACKEND_ID,
            stage_normalized="written_test",
            stage_raw_label="在线笔试待完成（本周日 20:00）",
            progress_data_json=json.dumps(
                build_standard_progress_data(
                    stage_normalized="written_test",
                    stage_raw_label="在线笔试待完成（本周日 20:00）",
                    note="简历初筛已通过，请按时参加牛客网在线笔试。",
                ),
                ensure_ascii=False,
            ),
            last_dom_hash="sha256:tx8810bc319001ac",
            applied_at=now - timedelta(days=8),
            last_scanned_at=now - timedelta(hours=5),
            updated_at=now - timedelta(hours=3),
        ),
        Application(
            id="demo-app-alibaba",
            channel="portal",
            company_name="阿里巴巴",
            company_domain="talent.alibaba.com",
            industry="云计算",
            job_title="云原生后端 / 通义应用研发",
            city="杭州",
            salary_range="30k-48k·16薪",
            portal_url="https://talent.alibaba.com/campus/position-detail?positionId=demo-ali-008",
            progress_url="https://talent.alibaba.com/campus/my-applications",
            resume_id=DEMO_RESUME_BACKEND_ID,
            stage_normalized="hr_interview",
            stage_raw_label="HR 终面已完成 · 审批中",
            progress_data_json=json.dumps(
                build_standard_progress_data(
                    stage_normalized="hr_interview",
                    stage_raw_label="HR 终面已完成 · 审批中",
                    note="三轮技术面及 HR 面全部通过，等待最终薪资审批。",
                ),
                ensure_ascii=False,
            ),
            last_dom_hash="sha256:al10293fe09482cc",
            applied_at=now - timedelta(days=14),
            last_scanned_at=now - timedelta(hours=1),
            updated_at=now - timedelta(hours=1),
        ),
        Application(
            id="demo-app-deepseek",
            channel="portal",
            company_name="DeepSeek 深度求索",
            company_domain="careers.deepseek.com",
            industry="人工智能",
            job_title="Agent 基础设施工程师",
            city="北京",
            salary_range="40k-65k",
            portal_url="https://careers.deepseek.com/",
            progress_url="https://careers.deepseek.com/status",
            resume_id=DEMO_RESUME_AI_ID,
            stage_normalized="offer",
            stage_raw_label="已发放录用意向书 (OC)",
            progress_data_json=json.dumps(
                build_standard_progress_data(
                    stage_normalized="offer",
                    stage_raw_label="已发放录用意向书 (OC)",
                    note="恭喜！已收到正式录用意向书，HR 已同步薪资方案。",
                ),
                ensure_ascii=False,
            ),
            last_dom_hash="sha256:ds9900ff118822aa",
            applied_at=now - timedelta(days=16),
            last_scanned_at=now - timedelta(hours=6),
            updated_at=now - timedelta(minutes=20),
        ),
        Application(
            id="demo-app-xhs-boss",
            channel="boss",
            company_name="小红书",
            company_domain="job.xiaohongshu.com",
            industry="互联网",
            job_title="AI 应用工程师（搜索与推荐）",
            city="上海",
            salary_range="32k-50k·16薪",
            portal_url="https://www.zhipin.com/job_detail/demo-xhs-applied.html",
            progress_url="",
            resume_id=DEMO_RESUME_AI_ID,
            stage_normalized="interview_1",
            stage_raw_label="Boss HR 已约技术一面",
            progress_data_json=json.dumps(
                build_standard_progress_data(
                    stage_normalized="interview_1",
                    stage_raw_label="Boss HR 已约技术一面",
                    note="来自 Boss直聘同步：HR 邀请本周五下午 14:00 视频一面。",
                ),
                ensure_ascii=False,
            ),
            applied_at=now - timedelta(days=4),
            last_scanned_at=now - timedelta(minutes=25),
            updated_at=now - timedelta(minutes=30),
        ),
        Application(
            id="demo-app-jd",
            channel="portal",
            company_name="京东",
            company_domain="campus.jd.com",
            industry="互联网",
            job_title="后端开发工程师（零售技术）",
            city="北京",
            salary_range="25k-36k·16薪",
            portal_url="https://campus.jd.com/",
            progress_url="https://campus.jd.com/my_apply",
            resume_id=DEMO_RESUME_BACKEND_ID,
            stage_normalized="rejected",
            stage_raw_label="感谢信（简历库留存）",
            progress_data_json=json.dumps(
                build_standard_progress_data(
                    stage_normalized="rejected",
                    stage_raw_label="感谢信（简历库留存）",
                    note="该岗位 HC 已满，简历已进入集团人才库。",
                ),
                ensure_ascii=False,
            ),
            last_dom_hash="sha256:jd001928374655ab",
            applied_at=now - timedelta(days=12),
            last_scanned_at=now - timedelta(days=2),
            updated_at=now - timedelta(days=2),
        ),
    ]
    session.add_all(apps_rows)
    await session.flush()

    # 7. Boss Conversations
    boss_chats = [
        BossConversation(
            id="demo-boss-001",
            external_chat_id="boss_chat_xhs_8801",
            application_id="demo-app-xhs-boss",
            company_name="小红书",
            hr_name="林女士 · 技术招聘 HRBP",
            job_title="AI 应用工程师（搜索与推荐）",
            status_enum="interview_invite",
            last_message_preview="林同学你好，业务负责人看过简历非常认可，想约你本周五下午 14:00 进行技术一面，请问方便吗？",
            last_msg_hash="hash_xhs_001",
            suggested_reply="林女士您好！非常感谢反馈，本周五下午 14:00 时间完全方便，期待和面试官深入交流！请问需要提前准备作品演示或腾讯会议链接吗？",
            needs_attention=True,
            resume_sent=True,
            updated_at=now - timedelta(minutes=18),
        ),
        BossConversation(
            id="demo-boss-002",
            external_chat_id="boss_chat_bd_8802",
            application_id="demo-app-bytedance",
            company_name="字节跳动",
            hr_name="陈先生 · 抖音电商研发 Leader",
            job_title="后端研发工程师（高并发交易）",
            status_enum="asking_resume",
            last_message_preview="你好，看你的分布式缓存和 Go 项目很匹配我们组，方便发一份完整附件简历过来我直接推流程吗？",
            last_msg_hash="hash_bd_002",
            suggested_reply="陈老师您好！已为您发送附件简历，核心订单削峰与可观测性项目在简历第一页有详细指标，欢迎随时交流～",
            needs_attention=True,
            resume_sent=False,
            updated_at=now - timedelta(minutes=42),
        ),
        BossConversation(
            id="demo-boss-003",
            external_chat_id="boss_chat_mhy_8803",
            application_id="demo-app-mihoyo",
            company_name="米哈游",
            hr_name="周女士 · 校园招聘组",
            job_title="游戏后端与 AI 创作工具平台工程师",
            status_enum="written_test",
            last_message_preview="同学你好，AI 创作管线附加评测链接已发送到你的邮箱，请在 48 小时内查收并完成提交哦~",
            last_msg_hash="hash_mhy_003",
            suggested_reply="周女士您好，已收到通知！我会在明天晚间前完成提交，感谢提醒～",
            needs_attention=True,
            resume_sent=True,
            updated_at=now - timedelta(hours=2),
        ),
        BossConversation(
            id="demo-boss-004",
            external_chat_id="boss_chat_unitree_8804",
            company_name="宇树科技",
            hr_name="王先生 · 招聘经理",
            job_title="具身智能云端平台开发工程师",
            status_enum="follow_up",
            last_message_preview="方便问一下你目前的期望薪资范围，以及最快什么时候可以来杭州实习或正式入职吗？",
            last_msg_hash="hash_unitree_004",
            suggested_reply="王先生您好！我目前综合期望在 30k-40k 区间（可结合团队与期权综合沟通），预计 2 周内即可到岗参与项目，方便进一步电话沟通吗？",
            needs_attention=True,
            resume_sent=True,
            updated_at=now - timedelta(hours=3),
        ),
        BossConversation(
            id="demo-boss-005",
            external_chat_id="boss_chat_ali_8805",
            application_id="demo-app-alibaba",
            company_name="阿里巴巴",
            hr_name="赵女士 · 阿里云招聘",
            job_title="云原生后端开发工程师",
            status_enum="read",
            last_message_preview="[已读] 您好！我具备 Kubernetes / Go 云原生后端与分布式缓存优化经验...",
            last_msg_hash="hash_ali_005",
            suggested_reply=None,
            needs_attention=False,
            resume_sent=False,
            updated_at=now - timedelta(hours=7),
        ),
        BossConversation(
            id="demo-boss-006",
            external_chat_id="boss_chat_jd_8806",
            application_id="demo-app-jd",
            company_name="京东",
            hr_name="刘女士 · HR",
            job_title="后端开发工程师",
            status_enum="rejected",
            last_message_preview="感谢投递，目前本岗位更偏向 3 年以上社招同学，期待后续有机会合作。",
            last_msg_hash="hash_jd_006",
            suggested_reply=None,
            needs_attention=False,
            resume_sent=True,
            updated_at=now - timedelta(days=2),
        ),
    ]
    session.add_all(boss_chats)

    # 8. Agent Tasks & Masked Task Events (HITL Pre-Submit Confirm + Missing Field Prompt + Completed)
    task_hitl_submit = AgentTask(
        id="demo-task-hitl-submit",
        task_type="portal_apply",
        title="阿里云官网网申自动填表 · 待提交确认",
        status="awaiting_human",
        stage="pre_submit_confirm",
        ego_space_id="space_portal_01",
        related_entity_id="demo-lead-008",
        hitl_reason="已通过 L2 语义批量填表完成全部 14 项基础与教育字段（PII 已在本地还原），当前停留在最终提交按钮前，请你在 Ego Lite 预览核对后点击「确认提交」或「继续任务」。",
        hitl_type="pre_submit_confirm",
        metadata_json=json.dumps(
            {
                "company_name": "阿里云",
                "portal_url": "https://talent.alibaba.com/campus/position-detail?positionId=demo-ali-008",
                "filled_fields_count": 14,
            },
            ensure_ascii=False,
        ),
        created_at=now - timedelta(minutes=35),
    )
    task_missing_field = AgentTask(
        id="demo-task-missing-field",
        task_type="portal_apply",
        title="蔚来汽车飞书网申 · 缺失必填字段提问",
        status="awaiting_missing_field",
        stage="l2_form_fill",
        ego_space_id="space_portal_02",
        related_entity_id="demo-lead-007",
        hitl_reason="飞书招聘表单包含 2 个简历与扩展档案中未记录的必填项，回答后将自动沉淀到扩展档案并继续填表。",
        hitl_type="missing_field",
        missing_fields_json=json.dumps(
            [
                {
                    "key": "cet6_score",
                    "field_key": "cet6_score",
                    "label": "英语六级 (CET-6) 成绩",
                    "category": "education",
                    "required": True,
                    "placeholder": "例如：586",
                    "placeholder_hint": "例如：586",
                    "hint": "飞书网申表单必填项，填写后将自动沉淀到扩展档案",
                },
                {
                    "key": "expected_internship_months",
                    "field_key": "expected_internship_months",
                    "label": "可连续实习时长（月）",
                    "category": "custom_qa",
                    "required": True,
                    "placeholder": "例如：6个月",
                    "placeholder_hint": "例如：6个月",
                    "hint": "回答后后续网申将自动复用",
                },
            ],
            ensure_ascii=False,
        ),
        metadata_json=json.dumps({"company_name": "蔚来汽车"}, ensure_ascii=False),
        created_at=now - timedelta(minutes=15),
    )
    task_boss_done = AgentTask(
        id="demo-task-boss-scan",
        task_type="boss_scan",
        title="Boss直聘增量会话巡检（自动定时）",
        status="completed",
        stage="finished",
        ego_space_id="space_boss_main",
        metadata_json=json.dumps({"changed_chats": 3, "llm_tokens": 1420}, ensure_ascii=False),
        created_at=now - timedelta(minutes=20),
    )
    session.add_all([task_hitl_submit, task_missing_field, task_boss_done])
    await session.flush()

    session.add_all(
        [
            TaskEvent(
                task_id=task_hitl_submit.id,
                level="info",
                event_type="l2_snapshot",
                message="完成页面无障碍树快照，识别到 14 个表单项（手机号 000****0001 / 邮箱 de***@example.invalid 已脱敏映射）。",
                created_at=now - timedelta(minutes=36),
            ),
            TaskEvent(
                task_id=task_hitl_submit.id,
                level="hitl",
                event_type="hand_off",
                message="已触发提交前确认闸门（task.handOff），等待用户在 Ego Lite 核对并放行提交。",
                created_at=now - timedelta(minutes=35),
            ),
            TaskEvent(
                task_id=task_missing_field.id,
                level="warning",
                event_type="missing_field",
                message="检测到 2 个必填自定义字段（英语六级成绩、可实习时长），暂停填表并向控制台弹窗提问。",
                created_at=now - timedelta(minutes=15),
            ),
            TaskEvent(
                task_id=task_boss_done.id,
                level="success",
                event_type="boss_scan_done",
                message="增量 Diff 命中 3 条新消息（小红书约一面 / 字节索要简历 / 宇树追问薪资），其余 11 条会话 Hash 未变 0 Token 跳过。",
                created_at=now - timedelta(minutes=20),
            ),
        ]
    )

    # 9. LLM Usage Ledger (spanning last 7 days, realistic cache hit ~80% & peak/off-peak mix)
    usage_samples = [
        # (days_ago, hour_shanghai_utc_offset, model, purpose, effort, hit, miss, out, latency)
        (6, 18, "deepseek-flash", "resume_parse", "none", 0, 4200, 1100, 1420),
        (5, 19, "deepseek-flash", "market_analysis", "high", 6800, 1600, 2400, 5820),
        (5, 20, "deepseek-flash", "widget_generation", "high", 5200, 2100, 3100, 6430),
        (4, 2, "deepseek-flash", "portal_discovery", "low", 4100, 1500, 1450, 2210),
        (4, 15, "deepseek-flash", "form_fill_l2", "low", 14200, 2800, 920, 1850),
        (3, 17, "deepseek-flash", "widget_generation", "high", 5800, 1900, 2850, 5910),
        (3, 21, "deepseek-flash", "boss_chat_classify", "none", 8400, 950, 420, 780),
        (2, 14, "deepseek-flash", "form_fill_l2", "low", 16500, 2100, 880, 1720),
        (2, 19, "deepseek-flash", "progress_parse", "low", 9200, 1200, 640, 1340),
        (1, 16, "deepseek-flash", "boss_chat_classify", "none", 11200, 1100, 510, 820),
        (0, 1, "deepseek-flash", "portal_scan_offpeak", "low", 18400, 1800, 760, 1190),
        (0, 0, "deepseek-flash", "boss_chat_classify", "none", 12600, 1200, 480, 740),
    ]
    for days_ago, hours_ago, model, purpose, effort, hit, miss, out, latency in usage_samples:
        ts = now - timedelta(days=days_ago, hours=hours_ago)
        cost, off_peak = calculate_cost_rmb(
            model=model,
            input_cache_hit=hit,
            input_cache_miss=miss,
            output_tokens=out,
            dt=ts,
        )
        session.add(
            LlmUsageLedger(
                task_id=task_boss_done.id if purpose == "boss_chat_classify" else None,
                model=model,
                purpose=purpose,
                reasoning_effort=effort,
                input_cache_hit=hit,
                input_cache_miss=miss,
                output_tokens=out,
                is_off_peak=off_peak,
                cost_rmb=cost,
                latency_ms=latency,
                created_at=ts,
            )
        )

    await session.commit()
    return {
        "seeded": True,
        "already_exists": False,
        "message": "已成功加载演示数据（2 份简历、8 个岗位候选、8 条投递含字节/米哈游专属沙箱进度条、6 条 Boss 会话、3 条任务与近 7 天 DeepSeek 费用账本）。",
        "counts": {
            "resumes": 2,
            "job_leads": len(leads_data),
            "applications": len(apps_rows),
            "sandbox_templates": 2,
            "boss_conversations": len(boss_chats),
            "agent_tasks": 3,
            "llm_ledger_entries": len(usage_samples),
        },
    }
