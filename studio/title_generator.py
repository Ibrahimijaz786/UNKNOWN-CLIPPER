"""Adaptive Title & Description Generator for Unknown Clipper clips.

Generates candidate titles and descriptions conditioned on top-performing
historical patterns from the dashboard, while avoiding patterns tied to
low like-to-view ratios. Includes safety/accuracy guardrails.
"""
import json
import os
import random
import re
import threading
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import brain, config, growth_optimizer
from . import ai as ai_module
from . import config as config_module

# Configuration
TITLE_MAX_LENGTH = int(config_module.env("TITLE_MAX_LENGTH", "100"))
DESCRIPTION_MAX_LENGTH = int(config_module.env("DESCRIPTION_MAX_LENGTH", "2000"))
TITLE_CANDIDATES_COUNT = int(config_module.env("TITLE_CANDIDATES_COUNT", "5"))
DESCRIPTION_CANDIDATES_COUNT = int(config_module.env("DESCRIPTION_CANDIDATES_COUNT", "3"))
GUARDRAIL_ENABLED = config_module.env("TITLE_GUARDRAIL_ENABLED", "true") == "true"

# Patterns to avoid (associated with low like-to-view ratios)
NEGATIVE_PATTERNS = [
    r"subscribe.*now",
    r"like.*and.*subscribe",
    r"smash.*that.*like",
    r"turn.*on.*notifications",
    r"comment.*below",
    r"link.*in.*bio",
    r"check.*out.*my",
    r"follow.*me.*on",
    r"you.*won.t.*believe",
    r"this.*will.*shock",
    r"doctors.*hate.*him",
    r"one.*weird.*trick",
    r"secret.*they.*don.t.*want",
    r"clickbait",
]

# Positive patterns (associated with high like-to-view ratios)
POSITIVE_PATTERNS = [
    r"how.*to",
    r"why.*",
    r"the.*truth.*about",
    r"what.*happens.*when",
    r"i.*tried.*",
    r"my.*experience.*",
    r"step.*by.*step",
    r"complete.*guide",
    r"everything.*you.*need.*to.*know",
    r"pro.*tip",
    r"secret.*to",
    r"mistake.*to.*avoid",
    r"best.*way.*to",
]

# Title templates by variant style
TITLE_TEMPLATES = {
    "curiosity_gap": [
        "Why {topic} Is Not What You Think",
        "The Hidden Truth About {topic}",
        "What Nobody Tells You About {topic}",
        "The Secret Behind {topic}",
        "Why Everyone Is Wrong About {topic}",
    ],
    "shock_value": [
        "You Won't Believe What {topic} Does",
        "Shocking Truth About {topic} Revealed",
        "This Will Change How You See {topic}",
        "The {topic} Secret They Don't Want You To Know",
        "Warning: {topic} Might Shock You",
    ],
    "how_to": [
        "How To {topic} - Complete Guide",
        "Step-by-Step: How To {topic} Like a Pro",
        "The Ultimate {topic} Tutorial",
        "Master {topic} in Minutes",
        "Easy {topic} Tutorial for Beginners",
    ],
    "narrative_hook": [
        "My {topic} Journey: What I Learned",
        "The Day {topic} Changed Everything",
        "My Honest {topic} Story",
        "From Zero to Hero: My {topic} Story",
        "How {topic} Changed My Life",
    ],
}

# Description templates by variant
DESCRIPTION_TEMPLATES = {
    "curiosity_gap": [
        "Most people think they know about {topic}, but the reality is completely different. "
        "In this video, I reveal the hidden truth that changes everything you thought you knew.",
        "There's a secret about {topic} that most people never discover. "
        "Today, I'm pulling back the curtain to show you what's really going on.",
    ],
    "shock_value": [
        "You won't believe what I discovered about {topic}. This completely changes everything we thought we knew. "
        "Watch until the end for the shocking reveal!",
        "The truth about {topic} is far more shocking than anyone realizes. "
        "I investigated and found something that will completely change your perspective.",
    ],
    "how_to": [
        "Want to master {topic}? This complete step-by-step guide shows you everything from beginner to pro. "
        "Follow these exact steps and you'll be an expert in no time.",
        "Struggling with {topic}? This complete tutorial breaks down every step so anyone can do it. "
        "Save this video and follow along at your own pace.",
    ],
    "narrative_hook": [
        "My journey with {topic} taught me lessons I never expected. "
        "From complete beginner to confident expert, here's exactly what happened and what I learned along the way.",
        "I never expected {topic} to change my life this much. "
        "Here's my honest story - the struggles, the breakthroughs, and the results.",
    ],
}

# Hashtag suggestions by topic
HASHTAG_SUGGESTIONS = {
    "tech": ["#tech", "#technology", "#programming", "#coding", "#software"],
    "gaming": ["#gaming", "#gamer", "#videogames", "#gaminglife", "#esports"],
    "education": ["#education", "#learning", "#tutorial", "#howto", "#knowledge"],
    "lifestyle": ["#lifestyle", "#daily", "#motivation", "#inspiration", "#lifehacks"],
    "business": ["#business", "#entrepreneurship", "#startup", "#marketing", "#success"],
    "science": ["#science", "#physics", "#chemistry", "#biology", "#discovery"],
    "general": ["#viral", "#trending", "#fyp", "#shorts", "#reels"],
}


@dataclass
class TitleCandidate:
    title: str
    variant: str
    score: float
    pattern_match: str
    safety_check: bool = True
    warnings: List[str] = field(default_factory=list)


@dataclass
class DescriptionCandidate:
    description: str
    variant: str
    score: float
    hashtags: List[str]
    safety_check: bool = True
    warnings: List[str] = field(default_factory=list)


class TitleDescriptionGenerator:
    """Generates adaptive titles and descriptions based on performance patterns."""

    def __init__(self):
        self._negative_regex = re.compile("|".join(NEGATIVE_PATTERNS), re.IGNORECASE)
        self._positive_regex = re.compile("|".join(POSITIVE_PATTERNS), re.IGNORECASE)

    def _extract_topic(self, title: str, description: str, hook: str) -> str:
        """Extract the main topic from clip metadata."""
        # Simple topic extraction from title/hook/description
        text = f"{title} {hook} {description}".lower()
        
        # Remove common filler words
        filler = {"the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for", "of", "with", "by", "is", "it", "this", "that", "my", "your", "our", "their"}
        words = [w for w in re.findall(r'\b\w+\b', text) if w not in filler and len(w) > 2]
        
        # Return most frequent meaningful word(s)
        if words:
            from collections import Counter
            return Counter(words).most_common(3)[0][0]
        return "this"

    def _check_safety(self, text: str) -> Tuple[bool, List[str]]:
        """Check text for safety issues."""
        warnings = []
        
        if not GUARDRAIL_ENABLED:
            return True, warnings
        
        # Check for negative patterns
        neg_matches = self._negative_regex.findall(text.lower())
        if neg_matches:
            warnings.append(f"Contains clickbait-like patterns: {', '.join(set(neg_matches))}")
        
        # Check for fabricated claims
        fabricated_indicators = [
            r"guaranteed",
            r"100%.*work",
            r"always.*work",
            r"never.*fail",
            r"instant.*result",
            r"magic.*solution",
            r"secret.*formula",
        ]
        for pattern in fabricated_indicators:
            if re.search(pattern, text, re.IGNORECASE):
                warnings.append(f"Potentially exaggerated claim detected")
        
        # Length check
        if len(text) > TITLE_MAX_LENGTH * 2:
            warnings.append("Text exceeds recommended length")
        
        return len(warnings) == 0, warnings

    def _calculate_score(self, text: str, variant: str, positive_matches: int) -> float:
        """Calculate quality score for a candidate."""
        score = 0.5  # Base score
        
        # Positive pattern bonus
        score += min(positive_matches * 0.1, 0.3)
        
        # Length appropriateness
        if 20 <= len(text) <= 80:
            score += 0.1
        elif len(text) > 100:
            score -= 0.1
        
        # Variant appropriateness
        variant_bonus = {
            "curiosity_gap": 0.05,
            "shock_value": 0.03,
            "how_to": 0.08,
            "narrative_hook": 0.06,
        }.get(variant, 0)
        score += variant_bonus
        
        return min(max(score, 0.0), 1.0)

    def generate_titles(self, 
                       clip_metadata: Dict[str, Any],
                       policy_variant: Optional[str] = None,
                       count: int = None) -> List[TitleCandidate]:
        """Generate title candidates based on clip metadata and performance patterns."""
        count = count or TITLE_CANDIDATES_COUNT
        candidates = []
        
        # Extract topic
        title = clip_metadata.get("title", "")
        description = clip_metadata.get("description", "")
        hook = clip_metadata.get("hook", "")
        topic = self._extract_topic(title, description, clip_metadata.get("hook", ""))
        
        # Get policy variant if not specified
        if not policy_variant:
            try:
                optimizer = growth_optimizer.get_growth_optimizer()
                policy = optimizer._get_current_policy()
                variant_obj = optimizer.select_variant({
                    "topic": topic,
                    "duration": clip_metadata.get("duration", 30),
                })
                policy_variant = variant_obj.variant_id if variant_obj else "curiosity_gap"
            except Exception:
                policy_variant = "curiosity_gap"
        
        # Generate candidates using templates
        templates = TITLE_TEMPLATES.get(policy_variant, TITLE_TEMPLATES["curiosity_gap"])
        
        for i, template in enumerate(templates):
            if len(candidates) >= count:
                break
                
            # Generate variations
            for variation in [0, 1]:
                if variation == 0:
                    title = template.format(topic=topic.title())
                else:
                    # Add variation
                    variations = [
                        f"Ultimate {template.format(topic=topic.title())}",
                        f"{template.format(topic=topic.title())} (Watch Now)",
                        f"{template.format(topic=topic.title())} - Full Guide",
                    ]
                    title = random.choice(variations)
                
                # Safety check
                safe, warnings = self._check_safety(title)
                
                # Pattern matching
                positive_matches = len(self._positive_regex.findall(title.lower()))
                
                score = self._calculate_score(title, policy_variant, positive_matches)
                
                candidates.append(TitleCandidate(
                    title=title[:TITLE_MAX_LENGTH],
                    variant=policy_variant,
                    score=score,
                    pattern_match="positive" if positive_matches > 0 else "neutral",
                    safety_check=safe,
                    warnings=warnings,
                ))
        
        # Add some AI-generated titles if available
        try:
            ai_titles = self._generate_ai_titles(clip_metadata, policy_variant, count - len(candidates))
            candidates.extend(ai_titles)
        except Exception:
            pass
        
        # Sort by score and return top candidates
        candidates.sort(key=lambda x: x.score, reverse=True)
        return candidates[:count]

    def _generate_ai_titles(self, metadata: Dict, variant: str, count: int) -> List[TitleCandidate]:
        """Generate titles using AI."""
        try:
            topic = self._extract_topic(
                metadata.get("title", ""),
                metadata.get("description", ""),
                metadata.get("hook", "")
            )
            
            prompt = f"""Generate {count} engaging titles for a short video about {topic}.
            Style: {variant}
            Requirements:
            - Max {TITLE_MAX_LENGTH} characters
            - No clickbait or misleading claims
            - Engaging and accurate
            - Include relevant keywords
            Return as JSON array: {{"titles": ["title1", "title2", ...]}}"""
            
            out, _, _ = ai_module.call(
                ai_module.models()[0],
                prompt,
                {"type": "OBJECT", "properties": {"titles": {"type": "ARRAY", "items": {"type": "STRING"}}}, "required": ["titles"]},
                temperature=0.7,
                purpose="Title generation"
            )
            
            candidates = []
            for title in out.get("titles", [])[:count]:
                safe, warnings = self._check_safety(title)
                positive_matches = len(self._positive_regex.findall(title.lower()))
                score = self._calculate_score(title, variant, positive_matches)
                candidates.append(TitleCandidate(
                    title=title[:TITLE_MAX_LENGTH],
                    variant=variant,
                    score=score,
                    pattern_match="ai_generated",
                    safety_check=safe,
                    warnings=warnings,
                ))
            return candidates
        except Exception:
            return []

    def generate_descriptions(self,
                             clip_metadata: Dict[str, Any],
                             policy_variant: Optional[str] = None,
                             count: int = None) -> List[DescriptionCandidate]:
        """Generate description candidates with hashtags."""
        count = count or DESCRIPTION_CANDIDATES_COUNT
        candidates = []
        
        if not policy_variant:
            try:
                optimizer = growth_optimizer.get_growth_optimizer()
                variant_obj = optimizer.select_variant({})
                policy_variant = variant_obj.variant_id if variant_obj else "curiosity_gap"
            except Exception:
                policy_variant = "curiosity_gap"
        
        topic = self._extract_topic(
            clip_metadata.get("title", ""),
            clip_metadata.get("description", ""),
            clip_metadata.get("hook", "")
        )
        
        templates = DESCRIPTION_TEMPLATES.get(policy_variant, DESCRIPTION_TEMPLATES["curiosity_gap"])
        hashtags = self._suggest_hashtags(clip_metadata)
        
        for i, template in enumerate(templates):
            if len(candidates) >= count:
                break
            
            desc = template.format(topic=topic.title())
            
            # Add hashtags
            selected_tags = random.sample(hashtags, min(5, len(hashtags)))
            desc_with_tags = f"{desc}\n\n{' '.join('#' + t for t in selected_tags)}"
            
            safe, warnings = self._check_safety(desc_with_tags)
            positive_matches = len(self._positive_regex.findall(desc_with_tags.lower()))
            score = self._calculate_score(desc_with_tags, policy_variant, positive_matches)
            
            candidates.append(DescriptionCandidate(
                description=desc_with_tags[:DESCRIPTION_MAX_LENGTH],
                variant=policy_variant,
                score=score,
                hashtags=selected_tags,
                safety_check=safe,
                warnings=warnings,
            ))
        
        # AI-generated descriptions
        try:
            ai_descs = self._generate_ai_descriptions(clip_metadata, policy_variant, count - len(candidates))
            candidates.extend(ai_descs)
        except Exception:
            pass
        
        candidates.sort(key=lambda x: x.score, reverse=True)
        return candidates[:count]

    def _suggest_hashtags(self, metadata: Dict) -> List[str]:
        """Suggest relevant hashtags based on content."""
        text = f"{metadata.get('title', '')} {metadata.get('description', '')} {metadata.get('hook', '')}".lower()
        
        tags = set()
        for category, tags_list in HASHTAG_SUGGESTIONS.items():
            if any(keyword in text for keyword in category.split()):
                tags.update(tags_list)
        
        # Always include general tags
        tags.update(HASHTAG_SUGGESTIONS["general"])
        
        return list(tags)[:15]

    def _generate_ai_descriptions(self, metadata: Dict, variant: str, count: int) -> List[DescriptionCandidate]:
        """Generate descriptions using AI."""
        if count <= 0:
            return []
        
        try:
            topic = self._extract_topic(
                metadata.get("title", ""),
                metadata.get("description", ""),
                metadata.get("hook", "")
            )
            
            hashtags = self._suggest_hashtags(metadata)
            hashtag_str = " ".join(f"#{h}" for h in random.sample(list(hashtags), min(5, len(hashtags))))
            
            prompt = f"""Write {count} engaging descriptions for a short video about {topic}.
            Style: {variant}
            Include these hashtags naturally: {hashtag_str}
            Requirements:
            - Max {DESCRIPTION_MAX_LENGTH} characters
            - No clickbait or misleading claims
            - Engaging and accurate
            - Include call to action
            Return as JSON: {{"descriptions": ["desc1", "desc2", ...]}}"""
            
            out, _, _ = ai_module.call(
                ai_module.models()[0],
                prompt,
                {"type": "OBJECT", "properties": {"descriptions": {"type": "ARRAY", "items": {"type": "STRING"}}}, "required": ["descriptions"]},
                temperature=0.7,
                purpose="Description generation"
            )
            
            candidates = []
            for desc in out.get("descriptions", [])[:count]:
                safe, warnings = self._check_safety(desc)
                positive_matches = len(self._positive_regex.findall(desc.lower()))
                score = self._calculate_score(desc, variant, positive_matches)
                hashtags = self._suggest_hashtags({})
                candidates.append(DescriptionCandidate(
                    description=desc[:DESCRIPTION_MAX_LENGTH],
                    variant=variant,
                    score=score,
                    hashtags=hashtags[:5],
                    safety_check=safe,
                    warnings=warnings,
                ))
            return candidates
        except Exception:
            return []


# Global instance
_title_generator: Optional[TitleDescriptionGenerator] = None
_generator_lock = threading.Lock()


def get_title_generator() -> TitleDescriptionGenerator:
    global _title_generator
    with _generator_lock:
        if _title_generator is None:
            _title_generator = TitleDescriptionGenerator()
        return _title_generator


def generate_clip_titles(clip_metadata: Dict[str, Any],
                        policy_variant: Optional[str] = None,
                        count: int = None) -> List[Dict]:
    """Generate title candidates for a clip. Returns list of dicts."""
    generator = get_title_generator()
    candidates = generator.generate_titles(clip_metadata, policy_variant, count)
    return [asdict(c) for c in candidates]


def generate_clip_descriptions(clip_metadata: Dict[str, Any],
                              policy_variant: Optional[str] = None,
                              count: int = None) -> List[Dict]:
    """Generate description candidates for a clip. Returns list of dicts."""
    generator = get_title_generator()
    candidates = generator.generate_descriptions(clip_metadata, policy_variant, count)
    return [asdict(c) for c in candidates]


def generate_clip_metadata(clip_metadata: Dict[str, Any],
                          policy_variant: Optional[str] = None) -> Dict[str, Any]:
    """Generate complete metadata package for a clip."""
    titles = generate_clip_titles(clip_metadata, policy_variant, 3)
    descriptions = generate_clip_descriptions(clip_metadata, policy_variant, 2)
    
    # Select best
    best_title = max(titles, key=lambda x: x["score"]) if titles else None
    best_desc = max(descriptions, key=lambda x: x["score"]) if descriptions else None
    
    return {
        "title": best_title["title"] if best_title else clip_metadata.get("title", ""),
        "description": best_desc["description"] if best_desc else clip_metadata.get("description", ""),
        "hashtags": best_desc["hashtags"] if best_desc else [],
        "title_candidates": titles,
        "description_candidates": descriptions,
        "policy_variant": policy_variant,
        "generated_at": time.time(),
    }