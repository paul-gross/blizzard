use super::examples::{
    CommandExample, ExampleMode, example_role, extract, tokenize, validate_example_surface,
};
use super::source::{Compiled, Source, compile};
use super::*;
use crate::grammar::{CONTEXT, Catalog, load};
use std::collections::BTreeSet;

fn leak(s: &str) -> &'static str {
    Box::leak(s.to_owned().into_boxed_str())
}

fn runtime(compiled: Compiled) -> &'static ContextCatalog {
    let topics = compiled
        .topics
        .into_iter()
        .map(|t| Topic {
            path: leak(&t.path),
            title: leak(&t.title),
            when_to_read: leak(&t.when_to_read),
            body: leak(&t.body),
            links: Box::leak(
                t.links
                    .iter()
                    .map(|l| leak(l))
                    .collect::<Vec<_>>()
                    .into_boxed_slice(),
            ),
        })
        .collect::<Vec<_>>();
    let aliases = compiled
        .aliases
        .iter()
        .map(|(a, p)| (leak(a), leak(p)))
        .collect::<Vec<_>>();
    Box::leak(Box::new(ContextCatalog {
        topics: Box::leak(topics.into_boxed_slice()),
        aliases: Box::leak(aliases.into_boxed_slice()),
    }))
}

fn page(when: &str, links: &[&str], body: &str) -> String {
    let mut text = format!("---\ntitle: {when} title\nwhen_to_read: {when}\n");
    if !links.is_empty() {
        text.push_str("links:\n");
        for l in links {
            text.push_str(&format!("  - {l}\n"));
        }
    }
    text + "---\n" + body
}

fn sources(files: &[(&str, String)]) -> (Vec<Source>, Vec<String>) {
    let mut dirs = BTreeSet::from([String::new()]);
    for (file, _) in files {
        let mut parts: Vec<_> = file.split('/').collect();
        parts.pop();
        for n in 1..=parts.len() {
            dirs.insert(parts[..n].join("/"));
        }
    }
    let sources = files
        .iter()
        .map(|(f, t)| Source {
            file: (*f).to_owned(),
            text: t.clone(),
        })
        .collect();
    (sources, dirs.into_iter().collect())
}

fn nested() -> Vec<(&'static str, String)> {
    vec![
        (
            "index.md",
            page(
                "Start here",
                &["work", "about"],
                "# Root\n\nPick a branch.\n",
            ),
        ),
        (
            "about.md",
            page("When curious", &[], "# About\n\n- one\n- two\n"),
        ),
        (
            "work/index.md",
            page(
                "When working",
                &["work/inspect", "work/deep"],
                "# Work\n\nRoutes only.\n",
            ),
        ),
        (
            "work/inspect.md",
            page(
                "When inspecting",
                &[],
                "# Inspect\n\n```sh\nwinter hub status\n```\n",
            ),
        ),
        (
            "work/deep/index.md",
            page("When deep", &["work/deep/leaf"], "# Deep\n"),
        ),
        (
            "work/deep/leaf.md",
            page("At the bottom", &["index"], "# Leaf"),
        ),
    ]
}

fn fixture() -> &'static ContextCatalog {
    let (s, d) = sources(&nested());
    runtime(compile(&s, &d).expect("valid fixture"))
}

fn read(catalog: &'static ContextCatalog, topic: Option<&str>) -> String {
    render_markdown(&read_context(topic, catalog, "winter hub context", "9.9.9").unwrap())
}

#[test]
fn indexes_serve_their_authored_bodies_and_routing_in_order() {
    let catalog = fixture();
    assert_eq!(
        read(catalog, None),
        "# Root\n\nPick a branch.\n\n## Next topics\n\n\
         - `winter hub context work` → When working\n- `winter hub context about` → When curious\n\n\
         <!-- source: builtin; cli_version: 9.9.9; topic: index -->\n"
    );
    assert_eq!(read(catalog, Some("index")), read(catalog, None));
    let work = read(catalog, Some("work"));
    assert_eq!(
        work,
        "# Work\n\nRoutes only.\n\n## Next topics\n\n\
         - `winter hub context work/inspect` → When inspecting\n- `winter hub context work/deep` → When deep\n\n\
         <!-- source: builtin; cli_version: 9.9.9; topic: work/index -->\n"
    );
    assert_eq!(read(catalog, Some("work/index")), work);
    assert_eq!(
        read(catalog, Some("work/deep")),
        read(catalog, Some("work/deep/index"))
    );
}

#[test]
fn leaves_return_only_their_own_content() {
    let catalog = fixture();
    assert_eq!(
        read(catalog, Some("work/inspect")),
        "# Inspect\n\n```sh\nwinter hub status\n```\n\n<!-- source: builtin; cli_version: 9.9.9; topic: work/inspect -->\n"
    );
    // A body without a terminal newline gains one on output only.
    let leaf = read(catalog, Some("work/deep/leaf"));
    assert!(
        leaf.ends_with(
            "# Leaf\n\n## Next topics\n\n- `winter hub context` → Start here\n\n\
             <!-- source: builtin; cli_version: 9.9.9; topic: work/deep/leaf -->\n"
        ),
        "{leaf}"
    );
    assert_eq!(
        catalog.resolve(Some("work/deep/leaf")).unwrap().body,
        "# Leaf"
    );
    for path in ["work/inspect", "about"] {
        let doc = read(catalog, Some(path));
        assert!(!doc.contains("# Root") && !doc.contains("# Work"), "{doc}");
    }
}

#[test]
fn addresses_resolve_only_through_the_catalog() {
    let catalog = fixture();
    for bad in [
        "",
        "/index",
        "index/",
        "Index",
        "work/../index",
        "work//inspect",
        "%77ork",
        "index.md",
        "/etc/passwd",
        "../about",
        "work/",
        "1work",
        "work_inspect",
        "work--x",
        "-work",
        "wörk",
    ] {
        assert_eq!(
            catalog.resolve(Some(bad)).err(),
            Some(ContextError::Invalid(bad.into())),
            "{bad}"
        );
    }
    for unknown in [
        "missing",
        "work/missing",
        "deep",
        "inspect",
        "artifact",
        "spec",
    ] {
        assert_eq!(
            catalog.resolve(Some(unknown)).err(),
            Some(ContextError::Unknown(unknown.into()))
        );
    }
}

fn refused(files: Vec<(&str, String)>, dirs: Option<Vec<String>>) -> String {
    let (s, d) = sources(&files);
    match compile(&s, &dirs.unwrap_or(d)) {
        Ok(_) => panic!("accepted an invalid catalog"),
        Err(e) => e,
    }
}

#[test]
fn invalid_catalogs_fail_the_build_by_source() {
    let with = |extra: Vec<(&'static str, String)>| {
        let mut files = nested();
        files.extend(extra);
        files
    };
    let mut duplicate = nested();
    duplicate.push(("about.md", page("Again", &[], "# Again\n")));
    assert!(refused(duplicate, None).contains("duplicate topic address `about`"));
    let collision = refused(
        with(vec![("work.md", page("Ambiguous", &[], "# W\n"))]),
        None,
    );
    assert!(
        collision.contains("work.md and work/index.md"),
        "{collision}"
    );
    let mut rootless = nested();
    rootless.remove(0);
    assert!(refused(rootless, None).contains("root index is missing"));
    let mut no_index = nested();
    no_index.retain(|(f, _)| *f != "work/deep/index.md");
    no_index[2].1 = page(
        "When working",
        &["work/inspect", "work/deep/leaf"],
        "# Work\n",
    );
    let missing = refused(no_index, None);
    assert!(
        missing.contains("work/deep/index.md: missing directory index"),
        "{missing}"
    );
    let orphan = refused(with(vec![("orphan.md", page("Never", &[], "# O\n"))]), None);
    assert!(orphan.contains("orphan.md: unreachable"), "{orphan}");
    let mut dangling = nested();
    dangling[1].1 = page("When curious", &["work/nowhere"], "# About\n");
    assert!(refused(dangling, None).contains("about.md: link `work/nowhere` names no topic"));
    let mut twice = nested();
    twice[0].1 = page("Start", &["work", "work/index", "about"], "# Root\n");
    assert!(
        refused(twice, None).contains("index.md: link `work/index` repeats target `work/index`")
    );
    let mut cueless = nested();
    cueless[1].1 = "---\ntitle: About\n---\n# About\n".into();
    assert!(refused(cueless, None).contains("about.md: missing required field `when_to_read`"));
    let mut untitled = nested();
    untitled[1].1 = "---\ntitle: \"  \"\nwhen_to_read: x\n---\n# About\n".into();
    assert!(refused(untitled, None).contains("about.md: field `title` must be one nonempty line"));
    let mut unknown = nested();
    unknown[1].1 = "---\ntitle: A\nwhen_to_read: x\norder: 1\n---\n# About\n".into();
    assert!(refused(unknown, None).contains("about.md: invalid frontmatter"));
    let mut empty = nested();
    empty[1].1 = page("When curious", &[], " \n\n");
    assert!(refused(empty, None).contains("about.md: field `body`"));
    let mut bare = nested();
    bare[1].1 = "# About\n".into();
    assert!(refused(bare, None).contains("about.md: missing leading frontmatter"));
    let badname = refused(with(vec![("Upper.md", page("x", &[], "# U\n"))]), None);
    assert!(badname.contains("not a valid topic address"), "{badname}");
    let text = refused(with(vec![("notes.txt", "x".into())]), None);
    assert!(text.contains("must be .md"), "{text}");
}

#[test]
fn emitted_records_are_deterministic_rust_literals() {
    let (s, d) = sources(&nested());
    let first = super::source::emit(&compile(&s, &d).unwrap());
    assert_eq!(first, super::source::emit(&compile(&s, &d).unwrap()));
    assert!(
        first.contains(r##"body: "# Inspect\n\n```sh\nwinter hub status\n```\n""##),
        "{first}"
    );
    assert!(first.contains(r#"("work/deep", "work/deep/index")"#));
}

#[test]
fn compiled_body_keeps_line_endings_and_strips_only_frontmatter() {
    let (s, d) = sources(&[(
        "index.md",
        "---\r\ntitle: Root\r\nwhen_to_read: Start\r\n---\r\n# Root\r\n\r\n- a\r\n".into(),
    )]);
    let compiled = compile(&s, &d).unwrap();
    assert_eq!(compiled.topics[0].body, "# Root\r\n\r\n- a\r\n");
}

#[test]
fn damaged_packaging_is_an_exit_without_output() {
    static TOPICS: [Topic; 1] = [Topic {
        path: "index",
        title: "Root",
        when_to_read: "Start",
        body: "# Root\n",
        links: &["gone"],
    }];
    static DAMAGED: ContextCatalog = ContextCatalog {
        topics: &TOPICS,
        aliases: &[],
    };
    let (mut out, mut err) = (Vec::new(), Vec::new());
    let result = serve(
        None,
        &DAMAGED,
        "winter-hub context",
        "1",
        &mut out,
        &mut err,
    );
    assert!(matches!(result, Err(Failure::Exit(1))));
    assert!(out.is_empty());
    assert!(
        String::from_utf8(err)
            .unwrap()
            .contains("packaged context catalog is damaged")
    );
    static EMPTY: ContextCatalog = ContextCatalog {
        topics: &[],
        aliases: &[],
    };
    assert!(matches!(EMPTY.verify(), Err(ContextError::Corrupt(_))));
}

#[test]
fn refusals_name_the_input_and_suggest_a_guide() {
    let first = CATALOG.topics[1].path;
    let mistyped = format!("{first}x");
    for (topic, message, tip) in [
        (
            "nope",
            "unknown guide 'nope'".to_owned(),
            "\u{1e}run 'winter runner context' to list the guides\u{1f}".to_owned(),
        ),
        (
            "../x",
            "invalid guide '../x'".to_owned(),
            "\u{1e}run 'winter runner context' to list the guides\u{1f}".to_owned(),
        ),
        (
            mistyped.as_str(),
            format!("unknown guide '{mistyped}'"),
            format!("\u{1e}did you mean '{first}'?\u{1f}"),
        ),
    ] {
        let (mut out, mut err) = (Vec::new(), Vec::new());
        let result = serve(
            Some(topic),
            &CATALOG,
            "winter runner context",
            "1",
            &mut out,
            &mut err,
        );
        let Err(Failure::Usage(text)) = result else {
            panic!("{topic} was not refused as usage");
        };
        assert!(out.is_empty() && err.is_empty());
        assert!(text.starts_with(&message) && text.contains(&tip), "{text}");
    }
}

#[test]
fn packaged_catalog_matches_its_sources() {
    CATALOG.verify().unwrap();
    let paths: Vec<_> = CATALOG.topics.iter().map(|t| t.path).collect();
    assert_eq!(
        paths,
        [
            "connection",
            "delivery",
            "exit-codes",
            "index",
            "overview",
            "runner-hosts",
            "variables",
            "work/control",
            "work/index",
            "work/inspect",
            "work/prepare",
            "work/respond",
            "workers",
        ]
    );
    assert_eq!(CATALOG.aliases, [("work", "work/index")]);
    let root = CATALOG.resolve(None).unwrap();
    assert_eq!(
        root.links,
        [
            "overview",
            "connection",
            "work/index",
            "delivery",
            "workers",
            "runner-hosts",
            "variables",
            "exit-codes"
        ]
    );
    for topic in CATALOG.topics {
        let source = std::fs::read_to_string(format!(
            "{}/context/topics/{}.md",
            env!("CARGO_MANIFEST_DIR"),
            topic.path
        ))
        .unwrap();
        assert!(source.ends_with(topic.body), "{} is stale", topic.path);
    }
}

/// Asserts each needle survives in the topic's prose, wherever the formatter wraps its lines.
fn mentions(path: &str, needles: &[&str]) {
    let body = CATALOG.resolve(Some(path)).unwrap().body;
    let flatten = |text: &str| text.split_whitespace().collect::<Vec<_>>().join(" ");
    let prose = flatten(body);
    for needle in needles {
        assert!(prose.contains(&flatten(needle)), "{path} lost `{needle}`");
    }
}

#[test]
fn overview_and_connection_cover_their_contract() {
    mentions(
        "overview",
        &[
            "Hub",
            "Tenant",
            "Project",
            "Chunk",
            "Graph",
            "Runner host",
            "| Runner ",
            "Worker",
            "`winter hub`",
            "`winter runner`",
            "Leased fleet worker",
            "Human operator or interactive assistant",
            "need not host a hub or a runner",
            "neither makes a session a fleet worker nor grants it operator authority",
        ],
    );
    mentions(
        "connection",
        &[
            "`--hub-url`",
            "`--tenant`",
            "`--project`",
            "`WH_URL`",
            "`WH_TENANT`",
            "winter hub login",
            "never in Markdown",
            "`winter hub --version`",
            "The hub reports its own version separately",
            "# Factory participation",
            "# Factory binding",
            "context/project/factory.md",
            "run `winter hub context` on a hub client or `winter runner context` on a runner",
            "ask the operator",
            "Do not\nsubstitute localhost",
            "no committed token",
        ],
    );
}

#[test]
fn work_branch_routes_to_its_leaves_through_both_roles() {
    let work = CATALOG.resolve(Some("work/index")).unwrap();
    assert_eq!(
        work.links,
        [
            "work/inspect",
            "work/prepare",
            "work/control",
            "work/respond"
        ]
    );
    assert!(
        !work.body.contains("```"),
        "the work index routes, it does not operate"
    );
    for prefix in ["winter hub context", "winter-runner context"] {
        let alias = render_markdown(&read_context(Some("work"), &CATALOG, prefix, "1").unwrap());
        let index =
            render_markdown(&read_context(Some("work/index"), &CATALOG, prefix, "1").unwrap());
        assert_eq!(alias, index);
        for leaf in work.links {
            assert!(
                index.contains(&format!("- `{prefix} {leaf}` → ")),
                "{index}"
            );
            read_context(Some(leaf), &CATALOG, prefix, "1").unwrap();
        }
    }
    for topic in CATALOG
        .topics
        .iter()
        .filter(|t| t.path.starts_with("work/"))
    {
        for needle in ["TODO", "TBD", "](", "blizzard hub"] {
            assert!(
                !topic.body.contains(needle),
                "{} holds `{needle}`",
                topic.path
            );
        }
        assert!(
            topic
                .links
                .iter()
                .all(|l| matches!(*l, "connection" | "delivery") || l.starts_with("work/")),
            "{} leans on a page outside its branch",
            topic.path
        );
    }
}

#[test]
fn work_leaves_cover_their_contract() {
    mentions(
        "work/inspect",
        &[
            "winter hub status",
            "winter hub chunk list",
            "winter hub chunk get",
            "winter hub chunk work-items",
            "winter hub events --chunk",
            "winter hub chunk transcript list",
            "`question list`, `decision list`",
            "changes nothing",
            "untrusted",
        ],
    );
    mentions(
        "work/prepare",
        &[
            "winter hub chunk ingest",
            "winter hub item create",
            "winter hub chunk group",
            "winter hub chunk depend",
            "`chunk release-dependency <chunk-id> <prerequisite>`",
            "winter hub chunk promote",
            "`chunk demote <chunk-id>`",
            "winter hub queue move",
            "winter hub backlog move",
            "Group, then declare prerequisites, then promote",
            "Declare only true prerequisites",
            "capability, not approval",
            "tenant's policy",
        ],
    );
    mentions(
        "work/control",
        &[
            "`chunk pause <chunk-id>`",
            "`chunk resume <chunk-id>`",
            "`chunk requeue <chunk-id>`",
            "`chunk restart <chunk-id>`",
            "`chunk detach <chunk-id>`",
            "`chunk stop <chunk-id>`",
            "`chunk done <chunk-id>`",
            "exactly one chunk",
            "Irreversible",
            "binds every later session",
        ],
    );
    mentions(
        "work/respond",
        &[
            "winter hub question list",
            "winter hub decision list",
            "winter hub question answer",
            "winter hub decision resolve",
            "answering one never\nresolves the other",
            "offered choice",
            "approval policy",
            "Only the first answer or resolution counts",
        ],
    );
    let prepare = CATALOG.resolve(Some("work/prepare")).unwrap().body;
    let at = |s: &str| prepare.find(s).unwrap();
    assert!(at("winter hub chunk group") < at("winter hub chunk depend"));
    assert!(at("winter hub chunk depend") < at("winter hub chunk promote"));
}

#[test]
fn delivery_workers_and_hosts_pin_their_distinctions() {
    mentions(
        "delivery",
        &[
            "`merge-on-checks`",
            "`fast-forward`",
            "`park`",
            "## Policy, checks and mergeability",
            "A successful read with no checks at all is not green",
            "## An external merge is not graph completion",
            "lands that repository's code and nothing else",
            "only its terminal node makes it `done`",
            "`events` shows what happened to the chunk",
            "needs the operator's authority",
        ],
    );
    mentions(
        "workers",
        &[
            "## Assignment versus participation",
            "arrive in its execution context",
            "Leased fleet worker",
            "Human operator or interactive assistant",
            "never a lease",
            "does not become one",
            "`Worker:`",
            "never names a graph's artifacts or reproduces a step's prompt",
        ],
    );
    mentions(
        "runner-hosts",
        &[
            "## Remote availability versus host-local control",
            "`winter hub runner-host list`",
            "`winter runner status`",
            "only the machine responsible for it has",
            "## Restarts reach every worker",
            "interrupts every runner it hosts and every worker session they spawned",
            "halts at its next step boundary",
            "Never restart a host",
            "hand off",
        ],
    );
}

/// The only examples a controlled scenario may execute: reads the diagnosis walkthrough issues.
const READ_ONLY_FIXTURES: [(&str, &str); 1] = [("connection", "chunk get")];

/// The diagnosis walkthrough reaches delivery evidence by following advertised routes from the root.
#[test]
fn adoption_walkthrough_follows_advertised_routes() {
    let route = [
        "index",
        "connection",
        "work/index",
        "work/inspect",
        "delivery",
    ];
    for pair in route.windows(2) {
        let from = CATALOG.resolve(Some(pair[0])).unwrap();
        let to = CATALOG.resolve(Some(pair[1])).unwrap();
        assert!(
            from.links
                .iter()
                .any(|l| CATALOG.resolve(Some(l)).unwrap().path == to.path),
            "{} does not route to {}",
            pair[0],
            pair[1]
        );
    }
    let fixtures: Vec<_> = CATALOG
        .topics
        .iter()
        .flat_map(|t| extract(t.path, t.body).unwrap())
        .filter(|e| e.mode == ExampleMode::ReadOnlyFixture)
        .collect();
    assert_eq!(fixtures.len(), 1, "{fixtures:?}");
    assert_eq!(fixtures[0].argv[..4], ["winter", "hub", "chunk", "get"]);
    mentions(
        "connection",
        &[
            "Participation grants neither operator authority nor a fleet-worker assignment",
            "not a client configuration format, and the client never reads them",
            "continue with `work`",
        ],
    );
    mentions(
        "index",
        &["reads nothing from a hub, a runner or your workspace"],
    );
    mentions(
        "work/inspect",
        &["is a delivery question: continue with `delivery`"],
    );
}

/// Topic prose teaches interfaces with placeholders; deployed identifiers, credentials and records stay out.
#[test]
fn topics_carry_no_deployment_identifiers_or_runtime_records() {
    let forbidden = [
        "ch_01",
        "rn_01",
        "lease_01",
        "wsrc_",
        "rh_01",
        "ghp_",
        "github_pat_",
        "Bearer ",
        "BLIZZARD_",
        "\"kind\":",
        "127.0.0.1",
        "grosscode",
    ];
    for topic in CATALOG.topics {
        // The variables guide notes each deprecated name, and only there.
        let body = match topic.path {
            "variables" => topic.body.split("## Deprecated names").next().unwrap(),
            _ => topic.body,
        };
        for needle in forbidden {
            assert!(!body.contains(needle), "{} carries `{needle}`", topic.path);
        }
        for example in extract(topic.path, topic.body).unwrap() {
            if example.mode == ExampleMode::ReadOnlyFixture {
                assert!(
                    READ_ONLY_FIXTURES
                        .contains(&(topic.path, example.argv[2..4].join(" ").as_str())),
                    "{}: {:?} is not an allowlisted read",
                    topic.path,
                    example.argv
                );
            }
            for arg in &example.argv {
                if let Some(url) = arg.strip_prefix("https://") {
                    assert!(
                        url.ends_with(".invalid"),
                        "{}: real destination {arg}",
                        topic.path
                    );
                }
            }
        }
    }
}

/// Every route lands on a packaged topic, so a corpus without the work branch advertises no work request.
#[test]
fn routes_resolve_without_unbuilt_branches() {
    for topic in CATALOG.topics {
        for link in topic.links {
            assert!(
                CATALOG.resolve(Some(link)).is_ok(),
                "{} → {link}",
                topic.path
            );
        }
    }
    if CATALOG.resolve(Some("work")).is_err() {
        assert!(CATALOG.topics.iter().all(|t| {
            !t.links
                .iter()
                .any(|l| *l == "work" || l.starts_with("work/"))
        }));
        assert!(
            CATALOG
                .topics
                .iter()
                .all(|t| !t.body.contains("context work ") && !t.body.contains("context work`"))
        );
    }
}

fn grammar(role: &str) -> Catalog {
    load(match role {
        "hub" => include_str!("../../../hub-cli/commands.json"),
        _ => include_str!("../../../runner-cli/commands.json"),
    })
}

fn example(line: &str) -> CommandExample {
    CommandExample {
        topic: "test".into(),
        argv: tokenize(line).unwrap(),
        mode: ExampleMode::SyntaxOnly,
    }
}

fn check(line: &str) -> Result<(), Failure> {
    let example = example(line);
    let (role, _) = example_role(&example.argv).expect("role");
    validate_example_surface(&example, &grammar(role))
}

#[test]
fn every_marked_example_matches_its_named_role() {
    let mut seen = 0;
    for topic in CATALOG.topics {
        for example in extract(topic.path, topic.body).unwrap() {
            let (role, _) = example_role(&example.argv).expect("example names a role");
            validate_example_surface(&example, &grammar(role))
                .unwrap_or_else(|e| panic!("{}: {:?}: {}", topic.path, example.argv, e.message()));
            seen += 1;
        }
    }
    assert!(seen >= 36, "{seen}");
}

/// Commands named inline in prose, such as a table's `winter runner status`, hold to their role's grammar too.
#[test]
fn inline_commands_match_their_named_role() {
    let mut seen = 0;
    for topic in CATALOG.topics {
        let mut fenced = false;
        let prose = topic.body.lines().filter(|line| {
            fenced ^= line.starts_with("```");
            !fenced && !line.starts_with("```")
        });
        for span in prose.flat_map(|line| line.split('`').skip(1).step_by(2)) {
            let Some(rest) = span.strip_prefix("winter ") else {
                continue;
            };
            if matches!(rest, "hub" | "runner")
                || rest.ends_with("--version")
                || rest.ends_with("--help")
                || rest.ends_with(" context")
            {
                continue;
            }
            check(span).unwrap_or_else(|e| panic!("{}: `{span}`: {}", topic.path, e.message()));
            seen += 1;
        }
    }
    assert!(seen >= 10, "{seen}");
}

#[test]
fn example_validation_accepts_marked_forms_and_refuses_drift() {
    for ok in [
        "winter hub chunk promote <chunk-id> --hub-url https://factory.example.invalid --tenant <tenant-id>",
        "winter hub status --project=<project-id> --json",
        "winter-hub chunk show <chunk-id>",
        "winter runner start --by operator --dir <runner-dir>",
        "winter-runner context work/inspect",
        "winter hub context",
        "winter hub status --help",
    ] {
        check(ok).unwrap_or_else(|e| panic!("{ok}: {}", e.message()));
    }
    for bad in [
        "winter hub chunk launch <chunk-id>",
        "winter hub chunk promote <chunk-id> --zzzz",
        "winter hub chunk",
        "winter runner chunk get <chunk-id>",
        "winter hub status extra",
        "winter hub context index extra",
        "winter hub login --hub-url",
        "winter hub chunk ingest <pointer> --by operator",
        "winter hub queue move <chunk-id> --position 0",
        "winter hub chunk answer <question-id> <answer>",
        "winter hub decision resolve <decision-id>",
        "winter hub question list --chunk <chunk-id>",
    ] {
        assert!(check(bad).is_err(), "{bad}");
    }
    assert!(example_role(&tokenize("blizzard hub status").unwrap()).is_none());
    for shell in [
        "winter hub status | cat",
        "winter hub status > out",
        "winter hub status; rm x",
        "winter hub status && x",
        "winter hub chunk get $(id)",
        "winter hub chunk get \"$CHUNK\"",
        "winter hub chunk get `id`",
        "winter hub chunk get <chunk id>",
    ] {
        assert!(tokenize(shell).is_err(), "{shell}");
    }
    assert_eq!(
        tokenize("a 'b c' \"d\\\"e\" <x-1>").unwrap(),
        ["a", "b c", "d\"e", "<x-1>"]
    );
    let fixture = CommandExample {
        mode: ExampleMode::ReadOnlyFixture,
        ..example("winter hub chunk get <chunk-id>")
    };
    validate_example_surface(&fixture, &grammar("hub")).unwrap();
}

#[test]
fn only_marked_blocks_are_examples() {
    let body = "```sh\nwinter hub chunk launch now\n```\n\n<!-- context-example: read-only-fixture -->\n\n```sh\nwinter hub status --json\n```\n";
    let found = extract("t", body).unwrap();
    assert_eq!(found.len(), 1);
    assert_eq!(found[0].mode, ExampleMode::ReadOnlyFixture);
    assert_eq!(found[0].argv, ["winter", "hub", "status", "--json"]);
    for bad in [
        "<!-- context-example: run-it -->\n```sh\nwinter hub status\n```\n",
        "<!-- context-example: syntax-only -->\ntext\n",
        "<!-- context-example: syntax-only -->\n```sh\nwinter hub status\nwinter hub status\n```\n",
    ] {
        assert!(extract("t", bad).is_err(), "{bad}");
    }
}

#[test]
fn both_roles_register_the_local_command_once() {
    for role in ["hub", "runner"] {
        let catalog = grammar(role);
        let context = &catalog["context"];
        assert!(!context.hidden && context.params.len() == 1 && context.params[0].argument);
    }
    for local in ["context", "help"] {
        let clash = format!(
            r#"{{"groups": {{"": {{"summary": "S", "headings": [{{"name": "N", "commands": ["{local}"]}}]}}}}, "commands": {{"{local}": {{"summary": "S"}}}}}}"#
        );
        assert!(std::panic::catch_unwind(|| load(&clash)).is_err());
    }
}

/// Every command's examples name that command in its own role and parse against its options.
#[test]
fn every_command_example_runs_its_own_command() {
    let mut seen = 0;
    for role in ["hub", "runner"] {
        let catalog = grammar(role);
        for (path, command) in catalog.iter() {
            for line in &command.examples {
                let example = example(line);
                let (named, skip) = example_role(&example.argv)
                    .unwrap_or_else(|| panic!("{role} {path}: `{line}` names no role"));
                // The local commands both roles share are spelled under one role.
                if ![CONTEXT, "help"].contains(&path.as_str()) {
                    assert_eq!(named, role, "{role} {path}: `{line}`");
                }
                let words: Vec<_> = path.split(' ').collect();
                assert_eq!(
                    example.argv[skip..skip + words.len()],
                    words,
                    "{role} {path}: `{line}` is an example of another command"
                );
                validate_example_surface(&example, &catalog)
                    .unwrap_or_else(|e| panic!("{role} {path}: `{line}`: {}", e.message()));
                seen += 1;
            }
        }
    }
    assert!(seen >= 100, "{seen}");
}

/// The names a client source reads through a literal, such as `i.var("BROWSER")`.
fn literal_reads(dir: &std::path::Path, names: &mut BTreeSet<String>) {
    for entry in std::fs::read_dir(dir).unwrap() {
        let path = entry.unwrap().path();
        if path.is_dir() {
            literal_reads(&path, names);
            continue;
        }
        if path.extension().is_none_or(|e| e != "rs") {
            continue;
        }
        let text = std::fs::read_to_string(&path).unwrap();
        for call in ["var(\"", "var_os(\"", "absolute(\""] {
            for (at, _) in text.match_indices(call) {
                // A role variable's suffix, as `role_var("TRACE_DEBUG")`, is a pair in setting_names.
                if text[..at].ends_with("role_") {
                    continue;
                }
                let rest = &text[at + call.len()..];
                let name = &rest[..rest.find('"').unwrap()];
                if name
                    .chars()
                    .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || c == '_')
                    && name != "OUT_DIR"
                {
                    names.insert(name.to_owned());
                }
            }
        }
    }
}

#[test]
fn variables_guide_names_every_variable_the_clients_read() {
    let projects = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("..");
    let mut read = BTreeSet::new();
    let mut deprecated = BTreeSet::new();
    for dir in [
        "fleet-cli-core/src",
        "fleet-cli-domain/src",
        "hub-cli/src",
        "runner-cli/src",
    ] {
        literal_reads(&projects.join(dir), &mut read);
    }
    for role in ["hub", "runner"] {
        for name in crate::setting_names::role(role) {
            read.insert(name.name.to_owned());
            deprecated.insert(name.legacy.to_owned());
        }
    }
    // Every variable a command's option takes from the catalog.
    for role in ["hub", "runner"] {
        let catalog: serde_json::Value = serde_json::from_str(match role {
            "hub" => include_str!("../../../hub-cli/commands.json"),
            _ => include_str!("../../../runner-cli/commands.json"),
        })
        .unwrap();
        for command in catalog["commands"].as_object().unwrap().values() {
            for param in command["params"].as_array().into_iter().flatten() {
                for field in ["env", "shown_env"] {
                    if let Some(name) = param[field].as_str() {
                        read.insert(name.to_owned());
                    }
                }
            }
        }
    }
    // Read by the TLS and time libraries, never named in the client source.
    read.extend(["SSL_CERT_DIR", "SSL_CERT_FILE", "TZ"].map(str::to_owned));
    for name in crate::identity::IDENTITY_NAMES {
        read.insert(name.current.to_owned());
        deprecated.insert(name.deprecated.to_owned());
    }
    let body = CATALOG.resolve(Some("variables")).unwrap().body;
    let (current, notes) = body
        .split_once("## Deprecated names")
        .expect("a deprecated-names note");
    let named = |text: &str| -> BTreeSet<String> {
        text.split('`')
            .skip(1)
            .step_by(2)
            .filter(|s| {
                s.len() > 1
                    && s.starts_with(|c: char| c.is_ascii_uppercase())
                    && s.chars()
                        .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || c == '_')
            })
            .map(str::to_owned)
            .collect()
    };
    assert_eq!(
        named(current),
        read,
        "the guide's variables and the source's"
    );
    let noted: BTreeSet<_> = named(notes).difference(&read).cloned().collect();
    assert_eq!(
        noted, deprecated,
        "the deprecated names are given only as a note"
    );
}

#[test]
fn topics_lists_every_guide_as_its_command_and_when_to_read_it() {
    let listing = render_listing(&CATALOG, "winter hub context");
    let lines: Vec<_> = listing.lines().collect();
    assert_eq!(lines.len(), CATALOG.topics.len() - 1);
    for topic in CATALOG.topics.iter().filter(|t| t.path != "index") {
        let address = topic.path.strip_suffix("/index").unwrap_or(topic.path);
        assert!(
            lines.iter().any(|l| {
                let (command, when) = l.split_once("  ").unwrap();
                command == format!("winter hub context {address}")
                    && when.trim() == topic.when_to_read
            }),
            "{address}"
        );
    }
    for required in ["variables", "exit-codes"] {
        assert!(CATALOG.resolve(Some(required)).is_ok(), "{required}");
    }
    assert!(
        CATALOG.resolve(Some(LISTING)).is_err(),
        "no guide hides the listing"
    );
}
