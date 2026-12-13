import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  BookOpen,
  Calendar,
  Clock,
  ArrowLeft,
  Sparkles,
  ChevronRight,
} from "lucide-react";
import ArticleBody from "../components/journal/ArticleBody";
import { CATEGORIES, JOURNAL } from "../components/journal/articles";
import "./Journal.css";

export default function Journal() {
  const { articleId } = useParams<{ articleId?: string }>();
  const [selectedCategory, setSelectedCategory] = useState<string>("all");
  const { articles, errors } = JOURNAL;

  const currentArticle = articleId ? articles.find((a) => a.id === articleId) : null;

  if (currentArticle) {
    return (
      <div className="journal-page article-view-mode">
        <div className="journal-kicker">
          <Link to="/journal" className="kicker-back-link">
            <ArrowLeft size={14} />
            <span>Back to Journal Index</span>
          </Link>
          <span className="kicker-divider">/</span>
          <span className="kicker-category">{currentArticle.category}</span>
        </div>

        <article className="journal-article">
          <header className="article-header">
            <div className="article-meta-top">
              <span className={`article-category-chip ${currentArticle.category.toLowerCase().replace(" ", "-")}`}>
                {currentArticle.category}
              </span>
              <span className="article-date">
                <Calendar size={13} />
                <span>{currentArticle.date}</span>
              </span>
              <span className="article-read-time">
                <Clock size={13} />
                <span>{currentArticle.readTime}</span>
              </span>
            </div>

            <h1 className="article-title">{currentArticle.title}</h1>
            <p className="article-subtitle">{currentArticle.subtitle}</p>

            <div className="article-authors-row">
              {currentArticle.authors.map((auth, idx) => (
                <div key={idx} className="author-card">
                  <div className="author-avatar">{auth.name[0]}</div>
                  <div>
                    <div className="author-name">{auth.name}</div>
                    <div className="author-role">{auth.role}</div>
                  </div>
                </div>
              ))}
            </div>

            <div className="article-tags-bar">
              {currentArticle.tags.map((t) => (
                <span key={t} className="article-tag">
                  {t}
                </span>
              ))}
            </div>
          </header>

          <div className="article-content-wrapper">
            <ArticleBody key={currentArticle.id} source={currentArticle.body} />
          </div>

          <footer className="article-footer">
            <div className="footer-nav-row">
              <Link to="/journal" className="back-btn">
                <ArrowLeft size={15} />
                <span>Return to Journal Index</span>
              </Link>
              <Link to="/dashboard" className="next-btn">
                <span>Explore Live Telemetry Dashboard</span>
                <ChevronRight size={15} />
              </Link>
            </div>
          </footer>
        </article>
      </div>
    );
  }

  const filteredArticles =
    selectedCategory === "all"
      ? articles
      : articles.filter((a) => a.category.toLowerCase() === selectedCategory.toLowerCase());

  return (
    <div className="journal-page">
      <div className="journal-kicker">
        <span className="kicker-pill">
          <BookOpen size={13} />
          <span>Optic Lab Journal</span>
        </span>
        <span className="kicker-divider">/</span>
        <span className="kicker-text">Explorable Explanations &amp; Lab Notes</span>
      </div>

      <header className="journal-hero">
        <div className="journal-hero-title-group">
          <h1>Optic Lab Research Journal</h1>
          <p className="journal-lead">
            Explorable explanations, failure-mode analyses, and empirical research notes on multi-frame computer vision and cel animation stitching.
          </p>
        </div>

        <div className="journal-callout-panel">
          <div className="callout-icon">
            <Sparkles size={20} />
          </div>
          <div className="callout-body">
            <strong>Distill-Style Interactive Explanations:</strong>
            <p>
              Rather than static figures, every article pairs rigorous mathematical reasoning with interactive browser widgets (diff loupes, timeline hold scrubbers, 3D layer stacks) to deconstruct real failure modes.
            </p>
          </div>
        </div>
      </header>

      {errors.map((msg) => (
        <div key={msg} className="journal-widget-error" role="alert">
          <strong>Content error:</strong> {msg}
        </div>
      ))}

      {/* Filter Tabs */}
      <div className="journal-filter-bar">
        <div className="filter-tab-list">
          {["all", ...CATEGORIES].map((cat) => {
            const isActive = selectedCategory.toLowerCase() === cat.toLowerCase();
            return (
              <button
                key={cat}
                className={`filter-tab-btn ${isActive ? "active" : ""}`}
                onClick={() => setSelectedCategory(cat)}
              >
                {cat === "all" ? "All Publications" : cat}
              </button>
            );
          })}
        </div>
        <span className="article-count">{filteredArticles.length} publications available</span>
      </div>

      {/* Article Grid */}
      <div className="journal-article-grid">
        {filteredArticles.map((art) => (
          <article key={art.id} className="journal-card">
            <div className="card-top-row">
              <span className={`article-category-chip ${art.category.toLowerCase().replace(" ", "-")}`}>
                {art.category}
              </span>
              <span className="card-date">
                <Calendar size={12} />
                <span>{art.date}</span>
              </span>
            </div>

            <h3 className="card-title">
              <Link to={`/journal/${art.id}`} className="card-title-link">
                {art.title}
              </Link>
            </h3>

            <p className="card-excerpt">{art.excerpt}</p>

            <div className="card-footer">
              <div className="card-tags">
                {art.tags.slice(0, 3).map((t) => (
                  <span key={t} className="mini-tag">
                    {t}
                  </span>
                ))}
              </div>
              <Link to={`/journal/${art.id}`} className="read-more-link">
                <span>Read article</span>
                <ChevronRight size={14} />
              </Link>
            </div>
          </article>
        ))}
      </div>
    </div>
  );
}
