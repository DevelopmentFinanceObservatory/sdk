// Generated from contract/v2/openapi.strict.json by `pnpm generate`. Do not edit by hand.
import type { UnknownPart } from "../core/unknown-part.ts";

export interface paths {
  "/v2": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /**
     * Service document
     * @description Any view= answers 400 request_invalid naming the parameter.
     */
    get: operations["getService"];
    put?: never;
    post?: never;
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/openapi.json": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /** The contract */
    get: operations["getOpenApi"];
    put?: never;
    post?: never;
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/search/resolve": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    get?: never;
    put?: never;
    /**
     * Interpret a question or parts, or describe a dataset
     * @description The one entry point for a model call. No question text travels in a URL. The body is a question, parts, or a base. Only a question body takes route. A base returns a one-part answer that describes the dataset. It makes no model call, reserves no spend, and is metered as read-heavy, like the options of a dataset. Accept text/event-stream asks for the stream. A base whose definition the engine refuses outright answers 200 with one unsupported part whose refusal has the engine's code, such as requested_option_unavailable. A derived base cannot be described, nor can an identity version 1 base whose shape names a variable, and each answers 200 with one unsupported part whose refusal is description_unavailable. A part that names a quarantined dataset id is an unsupported part whose refusal is identity_quarantined, so no event names the id. A base at either identity version, with or without party_totals, is described.
     */
    post: operations["resolveQuestion"];
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/datasets": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    get?: never;
    put?: never;
    /**
     * Store a definition, apply an edit, or derive
     * @description An edit whose set shape has another measure than the base's answers 422 edit_changes_shape at /set/shape. An edit of a base stored without a family, as a restore may store one, whose edited definition the taxonomy has families for answers 422 edit_changes_shape at /base, naming the families, since an edit sets no family; post the edited definition with one. A definition of a measure observed at places that names no role holds every place its data covers, and a derive over it has the column place. Where the full list of places is too large or cannot be read, its version holds the countries with data alone and says so in a coverage_below_scope warning. A definition of a flow that names its provider or its recipient and says nothing of the other holds the rows of every one, published group totals such as DAC countries among them, unless it names a variable and states party_totals left_out. A derive reads those rows without the group totals, as from a definition that opens the party with party_totals left_out, and no step can name the party. That holds where the definition opens the other party with party_totals kept too, since party_totals speaks of the parties in open_roles alone. A step that does answers 422 derive_step_invalid, with a next that stores the input with the party opened, unless its definition names a variable, which opens no party. open_roles takes provider and recipient. Any other role there, place included, a misspelt role in roles, and a null provenance facet answer 422 requested_option_unavailable at the member, since no version of the definition could build; leave place out, and give a code column, such as crsPurpose, a line for each code by an aggregate step over the dataset, or by binding it to a set of codes. A derive over a stored definition with either answers the same at the input. A graph's name for a side of a measured flow, such as creditor, answers 422 requested_option_unavailable at the role too; name provider or recipient. A derive step its input's lines rule out answers 422 derive_step_invalid at its member, with the reason as cause. A rank's period is one year (latest, the default, {"latest":-2} or 2020), {"last":3}, a span such as {"from":2015,"to":"latest"}, whose two bounds are both stated, or all. Over several years it ranks each line by one value, which operation makes of them, sum by default, mean, max or min. operation goes with a period of several years alone, and beside a period of one year, which latest is and a rank with no period reads, it answers 400 request_invalid at operation. With per_period true it ranks each of the years apart and takes no operation. Its limit is 1 to 1000 or all, and 10 by default. Its values are the amounts, and with output position, which takes per_period true and limit all, each line's position in its year. A rank with those two and no output answers 400 request_invalid at limit. partition_by names the columns to rank within, one or a list, and leaves out a key column of the input to rank. An aggregate gives one row for each year, and with period all one row for all years, a sum or a mean labelled with the years it covers and a max or a min with the year it comes from. Its by may then be an empty list, for one figure. An aggregate whose input is a definition may name in by, plain or at a level, a code column the definition leaves out, when every variable of its datasets has a code in that column and the codes do not overlap, as crsPurpose does. It may name a column bound to one code too, whose lines are then that code and the codes below it. A level above a bound code answers 422 rollup_not_summable, unless the definition binds the code at that level as well. Its lines add up to the total without the column, and a code nobody listed has a line of its own. Any other step that names such a column answers 422 derive_step_invalid, with the edit in its detail; it reads that aggregate instead. A line for a code is what was reported under that code alone, so 112 leaves out what stands under 11220. The latest year of the steps over such an aggregate is counted over its totals, without the column, since a code with no figure in a year has no amount, and so is that of the steps over a stored calculation that holds the aggregate. The steps over any other stored calculation, such as a filter or a rank, count their latest year over its own rows, so it can be another year than the same steps give in one derive. A quotient, share, difference or sum of two amounts of money needs one currency, the same prices, one base year and one deflator on both sides, and its build answers 422 derive_step_invalid with cause cross_frame_unit_mismatch where they differ or are not known, unless both sides are the same series in the same unit, or series that one publisher keeps in one currency at one base year, such as exports and GDP in the World Development Indicators. Amounts in local currency also need one place on both sides, so pair them by place, and no step puts those of several places into one figure or ranks them together, which answers cause unit_heterogeneous. A stored calculation is served as it was built, and these rules and the prices in unit_label apply from its next build. A definition with several statistical variables is read as their sum by every step but a filter, and one whose variables are of two measures, such as gross and net, answers 422 derive_step_invalid at the build, naming both. A filter on value keeps them apart, so a step over it that takes one variable refuses it. A step reads one code of a column whose codes overlap, such as dac2aAidType, from each dataset. A rank or an aggregate that makes one value of several years is served whatever the share of years its members have, and the version's date_coverage_partial warning states how many years it asks for and names the members with fewer. To aggregate some of the years, add a filter step on period before it. An aggregate that adds rows together and has a value in under half of the combinations of its members, and of its years where it keeps them apart, answers 422 derive_step_invalid with cause coverage_insufficient. Codes are not counted, since a member with nothing under a code is no gap. An aggregate adds rows together unless its input has one member of each column its by leaves out, and one year where it keeps no years. With allow_sparse true it is served at any share. An aggregate whose operation is sum takes leave_out, a list of up to 8 entries, each a column of its input and up to 100 values, and adds up without the members they name. A member goes with every member the data place inside it, so a party goes with its bodies, a code with the codes below it, and a group with its members as each version is built. The definition keeps the names, and a rebuild leaves out what its version did. A column the input lacks answers 422 derive_step_invalid at leave_out, and so does a code whose id the column's code list lacks, with cause left_out_member_absent. A build answers it with cause left_out_member_absent where a name has no row of its own in what the step adds up, left_out_group_without_members where it is a group whose members are not known, left_out_member_held where a row that stays may include its amounts, and stat_var_unresolved where no row is left. A rank is served at any share with or without allow_sparse. A combinations_missing warning states how many of the combinations have a value where such an aggregate, or a rank with per_period true, has under half. A filter compares period with a year, latest or {"latest":-4}, counted from the one latest period of the derive, which resolved_periods states. Members of a step that contradict one another answer 400 request_invalid at the member. The output of a growth, and of a rank or an aggregate that makes one value of several years, has one value a line for all of them, through any filter. A rank over it takes only period latest; any other answers 422 derive_step_invalid with cause derived_input_unusable at the rank's period, and a growth over it answers it at the growth's input. Positions are no amounts, so a rank, a share, a relative growth, or an aggregate or compare whose operation is sum over them answers 422 derive_step_invalid with cause derived_input_ordinal at the side that has them, and a growth by difference is allowed. The by of a share, compare or join is the columns it matches its two sides on, at most 8, stated as a column, a list of columns both sides call by the same name, or a map from each column of input to the column of of with the same members, such as {"recipient":"place"}. The rows name each column as input does, and every step also matches on period, which by does not name. A by that repeats a column of either side or names period answers 400 request_invalid at by. A column a side lacks answers 422 derive_step_invalid at by, with cause share_of_key_unknown for a share, whose of answers it at of unless by is a map, and role_ambiguous for a compare or a join. A compare matches every key column of both sides. It needs no by where both have the same key columns, and a by that says the same is stored as none; one that leaves a key column out answers 422 derive_step_invalid with cause role_ambiguous. Members of one side with no match on the other are left out of the rows, and the version's members_left_out warning of kind unmatched names and counts them. Members both sides have, in no common period, are left out too, under kind period_unmatched, and members a quotient would divide by zero in every period under kind zero_denominator. Whatever else a step leaves out unasked the same warning names, under the kinds of x-warning-codes, such as single periods one side lacks, members of a growth with no value in its first or last year or no change to state, and members of a rank with no value in its period. A period that runs backwards once the latest period is known fails the build with derive_step_invalid and cause period_ends_before_it_starts. A share by columns has a match, which the stored step states. keyed divides each line by the line of the total, the input or step of names, with the same members of those columns, and pooled divides every line by the sum of the total's lines. A total that sums places of several levels, such as countries beside regions, fails the build with derive_step_invalid and cause place_levels_mixed; a filter step on place that keeps members of one level settles it. Places of a level the graph does not state count as mixed. A step whose figures surely count the same amounts twice fails the build with derive_step_invalid too. The cause is series_counted_twice where it adds two series of which one includes some of the other, such as total and long-term debt; stock_added_over_years where it adds the years of an amount of money at one date, such as a debt; and share_part_outside where it divides a part by a total that has none of it, or that lies inside it. pointer names the step, and params the inputs and the series. Where it is not certain, the version is stored with an amounts_overlap warning, and so is a rebuild that gives a stored version again. A share by a map is keyed, and match pooled beside one answers 400 request_invalid at match. A share by a column or a list posted with no match is keyed where each column is a key column of the total. It is pooled where every column of the total is a column of the share's input outside by, or where the total is a single line and the input has one member of each column of by. Any other total leaves two readings, such as a total with some of the columns, one member of a column or the same column under another name, and answers 422 derive_step_invalid with cause share_of_key_unknown at the share's of until the share states its match. A share posted with match keyed over a total that lacks the column answers the same. A share whose total has the amounts of its input, as the same input or a sum of it that keeps the columns of by, divides each amount by itself. Unless it states match pooled, it answers 422 derive_step_invalid with cause share_of_itself at of, with a next that sends match pooled for the share of the total. A compare of an amount with itself answers 400 request_invalid at of. A fixed input whose version is withdrawn answers 410 version_withdrawn, or 410 version_replaced with next reading its successor, at the input's version, /derive/inputs/{name}/version or /inputs/{name}/version.
     */
    post: operations["postDataset"];
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/datasets/{id}": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /**
     * Definition, sentence, latest version
     * @description An identity version 1 spec_ id, or an ops_ id, that has a publishable mapping answers 308 to its identity version 2 dataset, for as long as the id map exists, which is for good. An ocv_ id is not mapped.
     */
    get: operations["getDataset"];
    put?: never;
    post?: never;
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/datasets/{id}/options": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /** Choices on one axis, with coverage */
    get: operations["getDatasetOptions"];
    put?: never;
    post?: never;
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/datasets/{id}/versions": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /**
     * Versions newest first
     * @description Every item has retention, and a temporary item has expires_at, as fresh as the short class makes them. since= lists later versions. One version's facts are at GET /v2/datasets/{id}/versions/{cv}, and version= answers 400 request_invalid with parameter version.
     */
    get: operations["listVersions"];
    put?: never;
    /** Get the latest version, building if needed */
    post: operations["requestVersion"];
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/datasets/{id}/versions/{cv}": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /**
     * Version facts
     * @description The version's facts, the same schema a version request answers with. files links each format the version can make. A version with no codebook lists no bundle, and no route lists the codebook. trace and inputs are rendered at read from the version's recorded manifest and inputs. Any view= answers 400 request_invalid naming the parameter. A withdrawn version answers 410 version_withdrawn, or 410 version_replaced with next reading its successor, and an expired one 410 version_expired with next its rebuild.
     */
    get: operations["getVersion"];
    put?: never;
    post?: never;
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/datasets/{id}/versions/{cv}/data": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /**
     * Files by format, or a paged JSON preview
     * @description A format the version cannot make answers 404 not_found, with a detail naming the formats it can. parquet, csv, xlsx and json have the same rows, columns and names, which are read from the graph when the version is built. An xlsx has them on its first sheet, data, and on a second, sources, the source, publisher, attribution, licence, licence_url and url of each source the version cites. They are read again only when a repair writes the files of a version that lacks its parquet, or when a build replaces the files of a version after storage loses one of them. stat_var is the variable's id without the `dcid:` prefix and stat_var_label its name. Each role has its name, its code and that code's system in <role>_code_system. unit_label, measurementMethod_label and provenance_label name the unit, the method and the source. Each property that the variables are broken down by, such as crsPurpose or dac2aAidType, is a column with its code, beside <property>_label. currency, price_basis and base_year are the parts of the unit of an amount of money. A version whose files were written before they had these columns keeps its files. A cell with no value is null in parquet and json and empty in csv and xlsx, which put an apostrophe before a text a spreadsheet would run as a formula. frame is the canonical frame, for one use, checking a version id. Its rows are the ones the id is computed from, its stat_var has the `dcid:` prefix, a derived version's column of codes has the prefix stat_var_, and it has no names or added columns, so read parquet for anything else. The xlsx is written from the parquet, and the bundle from the csv and the codebook written with them, so a version with no codebook makes no bundle. A version whose parquet is not written yet answers parquet, json and xlsx, one prepared before included, with 503 service_unavailable, cause file_pending and Retry-After. A version kept from a pinned frame has its frame and its csv, whose names are empty until its parquet is written, and no bundle, since it has no codebook. Only a repair, or a build after storage loses one of its files, writes the codebook. An xlsx of a version with too many rows for a sheet answers 422 too_many_rows with next naming GET /v2/datasets/{id}/versions/{cv}/data?format=parquet. A withdrawn version answers 410 version_withdrawn, or 410 version_replaced with next reading its successor, and an expired one 410 version_expired with next its rebuild. An anonymous caller past the day's file redirects answers a file with 429 allowance_exhausted, with Retry-After and the X-RateLimit headers of the daily count, and still reads format=json.
     */
    get: operations["getData"];
    put?: never;
    post?: never;
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/jobs/{id}": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /**
     * Job state, progress, result or problem
     * @description The one named GET write. A job read re-dispatches a job whose dispatch was lost or whose lease lapsed. A succeeded job's result names the exact version, and every continuation reads that version, never sending the version request again. A failed job's problem depends on who reads it. For a build stopped at its starting caller's queue cap, that caller reads 429 rate_limited and any other reader reads 503 capacity_exhausted. Without Prefer wait, a bearer token that does not resolve reads as another reader, and the read answers the job. An API key that is not valid or cannot be checked answers 401 or 503, and two different credentials or a repeated header answer 400 request_invalid, on every read, with or without a wait.
     */
    get: operations["getJob"];
    put?: never;
    post?: never;
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/graph/node": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /**
     * Batch get, name lookup, or list by kind
     * @description Choose exactly one of id, name or kind. The body's mode says which was chosen. Pagination applies to JSON kind listings. Page tokens refer to the current release and listing. Any view= answers 400 request_invalid naming the parameter.
     */
    get: operations["getNodes"];
    put?: never;
    post?: never;
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/graph/node/detail": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /** One node with documentation and coverage */
    get: operations["getNodeDetail"];
    put?: never;
    post?: never;
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/graph/node/members": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /** A node's members by relation, paged */
    get: operations["getNodeMembers"];
    put?: never;
    post?: never;
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/components": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /** owner=me, or listed=true for the Library */
    get: operations["listComponents"];
    put?: never;
    /**
     * Create a component or page
     * @description A citation is its own kind, {kind citation, source {dataset, version}}, and its 201 makes the version permanent. Its source names a version, and it is always published, so it takes no published member. A signed-in owner creates one under the daily citation count, and its 51st in a UTC day answers 429 allowance_exhausted. A first-party token with subject website and scope components creates one with no daily count. A guest or a caller without a token answers 401 unauthenticated with the insufficient_scope challenge. A citation is removed by DELETE, and its version stays permanent. Publishing another kind cites nothing. Idempotency-Key identifies the create. The same key with the same body returns the component the first request made, and a request that arrives while the first is running joins it. Bodies are compared by value. Member order does not matter, 10 equals 10.0, and published true and listed false equal leaving the member out. The same key with another body answers 422 idempotency_key_reused and writes nothing. A key is free for any body after 24 hours, once the component it made is withdrawn, or when its create was refused. A key whose create has not settled stays bound to its body until it does, even after 24 hours. A retry that overlaps the withdrawal of its component answers as if the withdrawal had finished, with 201 and a new component. A replay adds nothing to the daily counts. The answer is the component as stored, without its drawing, which GET serves. A page can list components by id, show them as an item states them, and state new ones inline. The components it makes for its items are stored with it, all or none, under the page's Idempotency-Key. All items are checked, and the new ones drawn, before any is stored. A page refused for its items answers the problem of one of them, whose pointer names it, and params.items lists that of every one. It is the first in page order whose action is not retry, or the first of all where every action is. A body that does not match its schema names its first fault alone. A 410 names in the same way each item saved on the version that is gone. The outcome of the commit can be unknown, when the request deadline cuts it or a connection is lost before it is confirmed. That answers an error, and the component may exist. Repeating the request with the same Idempotency-Key and body is safe. It returns the component if one was stored, and never makes a second one.
     */
    post: operations["createComponent"];
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/components/{id}": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /**
     * A component drawn on its data
     * @description A v1 component or share id answers 308 to the component mapped from it, and a page's share_code to the page. A page mapped from a live v1 share follows the share's revisions. When a takedown withdraws an item, the item stays withdrawn on the page until the share's next revision, even after the share's v1 slot moves to a version that was not taken down.
     */
    get: operations["getComponent"];
    put?: never;
    post?: never;
    /**
     * Withdraw
     * @description The owner withdraws a component with If-Match, which is compared by its stored-state part only, so a takedown never draws the component and never waits for the graph. A component whose drawing is unavailable is withdrawn with the validator its read's problem returns. Withdrawing a page also withdraws the components that the request which made the page made for its items, inline or as a copy. One that another owner has, or that another page still shows, in any revision, stays, and so does a component that the page names by its id. Withdrawing a citation leaves its version permanent. The answer is the component as stored, with withdrawn true. The same request sent again within 24 hours, with the same If-Match, answers it again, and any other DELETE of a withdrawn component answers 410 component_withdrawn. A 503 withdraws nothing, except where the outcome of the commit is unknown. The request deadline can cut the commit, or a connection can be lost before it is confirmed. Such a request answers an error, and the component may be withdrawn. Either way the same request is safe to send again.
     */
    delete: operations["withdrawComponent"];
    options?: never;
    head?: never;
    /**
     * Revise
     * @description application/merge-patch+json with If-Match. The answer is the component as this patch stored it, without its drawing, which GET serves. A citation is not revised, and a patch of one answers 400 request_invalid. A patch that replaces source or select draws the new selection before it stores anything, and can answer 422 or 503 with nothing stored. A patch that changes neither reads no label from the graph. version_expired and version_withdrawn apply when the result is published and when the patch changes source or select. A patch that leaves the component unpublished and source, select and items alone is stored whatever the state of the version. An expired or withdrawn drawing already saved on a page does not refuse a change of its items. An unpublish that also changes items keeps the versions of the drawings that stay saved on the page, so it can answer 503 with nothing stored. A guest's page keeps none while it is unpublished. When the drawn version has itself expired or been withdrawn, a published result needs a patch that replaces source. The same request sent again within 24 hours, with the same caller, component, If-Match and body, is not stored twice. It answers as the first did while the state that one stored still stands, 412 edit_conflict with the current validator once another write has changed the component, and 410 component_withdrawn once it is withdrawn. A 503 means this request stored nothing, except where the outcome of the commit is unknown. The request deadline can cut the commit, or a connection can be lost before it is confirmed. Such a request answers an error, the change may be stored, and the same request is safe to send again. One error can follow a stored change. A takedown of the drawn version that arrives while the patch finishes withdraws the component and answers 410 version_withdrawn or version_replaced, and later reads answer 410 component_withdrawn.
     */
    patch: operations["reviseComponent"];
    trace?: never;
  };
  "/v2/components/{id}/fix": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    get?: never;
    put?: never;
    /**
     * Fix a live component on the version it draws
     * @description Sent with If-Match. The component's source then names the version it draws. On a page, every item the caller owns is fixed in the same transaction, and the page keeps each at its fixed revision. An item another caller owns, or one that is withdrawn, stays as it is. version_expired and version_withdrawn apply to a published result and to every version this request fixes. An item that is already fixed is not checked. A note has nothing to fix and a citation is fixed already, and both answer 400 request_invalid. The answer, a repeat of the request and an unknown outcome are those of the PATCH of the component.
     */
    post: operations["fixComponent"];
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v2/mcp": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    get?: never;
    put?: never;
    /**
     * MCP over Streamable HTTP
     * @description JSON-RPC 2.0 per the MCP Streamable HTTP transport. Not modelled in detail. GET answers 405 method_not_allowed with Allow POST, so the server opens no standing stream.
     */
    post: operations["mcp"];
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v/{cv}": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /**
     * The citation link of a version
     * @description The link cite_as prints, outside the API major. A request whose Accept prefers text/html gets the version's landing page. Any other request answers 303 to /v2/datasets/{id}/versions/{cv}. A withdrawn version answers 410 version_withdrawn, a replaced one 410 version_replaced, an unknown cv_ 404 version_unknown, and an id that is no cv_ 404 not_found. Responses vary on Accept.
     */
    get: operations["getCitation"];
    put?: never;
    post?: never;
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
  "/v/{cv}/data": {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    /**
     * The data link of a cited version
     * @description Answers 303 to the version's data link, GET /v2/datasets/{id}/versions/{cv}/data with the same format. Another format answers 400 request_invalid naming the parameter. A withdrawn version answers 410 version_withdrawn, a replaced one 410 version_replaced, an unknown cv_ 404 version_unknown, and an id that is no cv_ 404 not_found. Responses vary on Accept.
     */
    get: operations["getCitationData"];
    put?: never;
    post?: never;
    delete?: never;
    options?: never;
    head?: never;
    patch?: never;
    trace?: never;
  };
}
export type webhooks = Record<string, never>;
export interface components {
  schemas: {
    SpecId: string;
    VersionId: string;
    /** @description A dataset id where an old id is accepted. On GET /v2/datasets/{id}, its options, a version request and the versions list, an old id with a publishable mapping answers 308 to the same path on its identity version 2 dataset. GET /v2/datasets/{id}/versions/{cv} and its data serve a version stored under the old id in place, and redirect only a mapped version. In a request body a mapped old id is replaced by its identity version 2 id before anything is stored, so a response names identity version 2 ids. Once /api/v1 is removed, an old id with a held record answers 410 dataset_not_carried_over. */
    DatasetOrOldId: components["schemas"]["SpecId"] | string;
    Ulid: string;
    JobId: string;
    ComponentId: string;
    ReleaseId: string;
    /** @description A Data Commons id. Contains slashes. */
    NodeId: string;
    Action: ("retry" | "fix" | "stop") | (string & {});
    Problem: {
      /** Format: uri */
      type: string;
      title?: string;
      status: number;
      detail?: string;
      /** @description A code the client does not know is read by its action, and by its status where it has none. */
      code: string;
      action: components["schemas"]["Action"];
      retry_after?: number;
      /** @description A sub-code that narrows a code, such as file_pending or build_interrupted under service_unavailable; the reason of a derive_step_invalid; spend_share_spent or spend_in_flight under model_unavailable; and build_over_anonymous_cap under unauthenticated. x-problem-registry lists each code's causes, and a cause can be added to any code. A client that does not know a cause ignores it and reads the code. */
      cause?: string;
      /** @description The values the problem names, and on a page refused for its items the problem of each. */
      params?: {
        /** @description On a write of a page that its items refuse, the problem of each item at fault, in page order. The problem itself is that of the first whose action is not retry, or of the first where every action is. */
        items?: components["schemas"]["ItemProblem"][];
      } & components["schemas"]["ProblemParamsExtensible"];
      /** @description The JSON pointer of the body member the problem is about. On a build that a step fails, it points into the body that stores the definition, such as /derive/steps/0, or /derive/inputs/aid where the step is one of that input's own. */
      pointer?: string;
      /** @description The query parameter or header the problem is about, such as view or rebuild. */
      parameter?: string;
      /** @description On a 422 problem only, as in a refusal. */
      alternatives?: components["schemas"]["AlternativeList"];
      next?: components["schemas"]["NextRequest"][];
      /** @description The withdrawal validator of the component's stored state, the same as the response's ETag. It is on a 412 edit_conflict and on a problem of a component read by its owner or a curator, where ComponentProblemETag states it. PATCH and DELETE accept it as If-Match. */
      current?: string;
      trace_id?: string;
    };
    /** @description The values the problem names, read by the same parser as a refusal's params. unauthenticated with cause build_over_anonymous_cap carries rows_estimated and cap where the build is over the rows an anonymous caller may build, and requests_estimated and requests_cap where it is over the source requests. derive_step_invalid with cause series_counted_twice, stock_added_over_years or share_part_outside carries step, inputs and members, amounts, period and periods where it has them, and others. With cause period_ends_before_it_starts it carries step, from and to. */
    ProblemParams: {
      frame_reason?: string;
      share_issues?: {
        pointer: string;
        member?: string;
      }[];
      /** @description On allowance_exhausted, the daily allowance that is spent, by its name in the limits of GET /v2. answer counts the parts of answers. build counts the builds that version requests start. write counts the datasets sent to POST /v2/datasets. read-heavy counts the reads that search or draw, such as the options of a dataset and the reads of components. file_redirects counts the links to files. component_writes counts the components made, changed and fixed. cite counts the citations made. call counts the metered requests made with an account's API keys, or with one key that has a daily cap. */
      allowance?:
        | (
            | "answer"
            | "build"
            | "write"
            | "read-heavy"
            | "file_redirects"
            | "component_writes"
            | "cite"
            | "call"
          )
        | (string & {});
      rows_estimated?: number;
      cap?: number;
      requests_estimated?: number;
      requests_cap?: number;
      /** @description The as of the step at fault. It is the last step where the build could not tell which. */
      step?: string;
      /** @description The names of the inputs that have the series at fault. */
      inputs?: string[];
      /** @description The series at fault. Of two that share amounts, the first includes the second where one does. Of a share, the first is the part and the second the total, which are one node twice where the two sides have the same series. Of an amount at one date there is one, or a second where one of the years is of a series inside it. Of one amount that two of the sums added to each other both have there is one. Each is a node of the graph under its own name, which can differ from what detail calls the amount and has no place or party, so a client uses members for ids and shows amounts or detail. */
      members?: components["schemas"]["LabelledNode"][];
      /** @description The amounts that detail names, in its words and with its quotation marks, each with its place or party where detail gives one. They are in the order of members, but can be more or fewer: one series of two donors is one member and two amounts, and a series inside another can be a member that detail does not name. A side of a share without a name of its own is called by its place, such as the denominator. Absent where detail names no amount, as where it says two series. */
      amounts?: string[];
      /** @description With rate_coverage_gap at constant prices, every base year at which the same rows convert, as ascending spans of first and last year, as a refusal's params state it. Empty where none does, as for a dataset whose own years lack a rate. */
      base_years?: {
        from: number;
        to: number;
      }[];
      /** @description A period of the amounts at fault. */
      period?: string;
      /** @description The first year of the period of the step at fault, as a build found it from the latest period of the inputs. */
      from?: string;
      /** @description The last year of the period of the step at fault. */
      to?: string;
      /** @description Every period of one amount that two of the sums added to each other both have, or the first two of the years added of an amount at one date. Absent for a share and for two series. */
      periods?: string[];
      /** @description The id of the calculation with the fault, where that is an input or one under it. step, inputs and others are then those of its definition. pointer is the input of the posted definition that is, or reads, that calculation. */
      dataset?: string;
      /** @description The first fault of each other kind in the same steps, since a build checks for two series that share amounts, for years added of an amount at one date, and for a share of a total without its part. A build after an edit can find another of a kind. Each has the cause, detail, pointer and params that a problem about it alone would have. */
      others?: {
        cause: string;
        detail: string;
        pointer?: string;
        params: {
          step: string;
          inputs: string[];
          members: components["schemas"]["LabelledNode"][];
          amounts?: string[];
          period?: string;
          periods?: string[];
        };
      }[];
    };
    /** @description A request that follows, given by its method and href, and for a POST or PATCH exactly one of body and body_schema. With body it is ready to send as it is. With body_schema it is a template, whose body the caller writes to the named request schema. `next` is a list of these everywhere (answer, refusal, problem, version facts). */
    NextRequest: {
      /** @description GET, POST, PATCH or DELETE. A method outside the list is a request the client does not know and leaves alone. */
      method: string;
      href: string;
      /** @description The body to send, as it is. */
      body?: Record<string, never>;
      /** @description The request schema the caller writes the body to, by its name under components/schemas, such as DatasetCreateRequest for a derive the caller writes. */
      body_schema?: string;
    } & unknown;
    /** @description The answer. A response omits a member that has no value. */
    Answer: {
      release: components["schemas"]["ReleaseId"];
      question: string;
      /** @description The answer's status. A status the client does not know reads as mixed, each part read by its own status. */
      status:
        | ("definite" | "candidates" | "no_data" | "unsupported" | "mixed" | "declined")
        | (string & {});
      sentence?: string;
      /** @description At most limits.answer_parts parts. */
      parts: components["schemas"]["Part"][];
      refusal?: components["schemas"]["Refusal"];
      warnings?: components["schemas"]["Warning"][];
      /** @description The ids of the guides that apply to the answer's datasets. The list can be incomplete, and absent though a guide applies, while the guide index is unavailable or partial, so a short or absent list does not show that no other guide exists. */
      guides?: string[];
      /** @description Requests that follow the answer. A POST /v2/datasets with body_schema DatasetCreateRequest is a derive the caller writes, with the dataset of any part that has both `dataset` and `steps` as its input. */
      next?: components["schemas"]["NextRequest"][];
      /**
       * Format: date
       * @description The UTC day a relative date such as "last year" was read against.
       */
      as_of: string;
      route?: components["schemas"]["Route"];
    } & unknown;
    /** @description Split by status, each with the members it requires. A part of any status may have alternatives. Only a definite part has open_axes and licence. A part whose status the client does not know is one it cannot read, and is not a part with no data. The client shows its sentence where it has one and still reads the other parts. */
    Part:
      | components["schemas"]["PartDefinite"]
      | components["schemas"]["PartCandidates"]
      | components["schemas"]["PartNoData"]
      | components["schemas"]["PartUnsupported"]
      | UnknownPart;
    PartDefinite: {
      index: number;
      question?: string;
      dataset: components["schemas"]["DatasetRef"];
      /** @description The ids of the answer's guides that apply to the part's dataset, most specific first. Each is among the answer's guides. Absent when the request asked for no guides or none applies. The list can be incomplete, and absent though a guide applies, while the guide index is unavailable or partial, so a short or absent list does not show that no other guide exists. */
      guides?: string[];
      sentence: string;
      /** @description The part's sentence as tokens, in order. Their texts concatenate to the part's sentence. A part whose engine answer states no sentence plan has none. */
      tokens?: components["schemas"]["Token"][];
      /** @description Everything the part names, in no order. Each node a token of the sentence holds is a name, and so is what the sentence leaves out. A source the question asks and the source the part serves are two names, even where they are one node. */
      names?: components["schemas"]["Name"][];
      steps?: components["schemas"]["AnswerStep"][];
      assumptions?: components["schemas"]["Assumption"][];
      departures?: components["schemas"]["Departure"][];
      coverage?: components["schemas"]["Coverage"];
      members?: components["schemas"]["Members"];
      preview?: components["schemas"]["PartPreview"];
      warnings?: components["schemas"]["Warning"][];
      partial?: boolean;
      alternatives?: components["schemas"]["AlternativeList"];
      /** @description true on a part where a cap cut the list of alternatives. */
      alternatives_truncated?: boolean;
      /** @description A definite part has one entry for every axis that varies across the variables it serves, whether the definition leaves the axis open or binds it to codes that differ. Only axes that apply to the measure are listed. */
      open_axes?: components["schemas"]["OpenAxis"][];
      /** @description Each role a definite part names no entity on, by role, with how many entities its dataset holds on it, such as 193 for every country or 1 for a worldwide total. */
      entity_axes?: components["schemas"]["EntityAxis"][];
      licence?: components["schemas"]["Licence"];
      /**
       * @description The part names one dataset. It can differ from what the question asked, such as other years, and departures lists the differences. A warning may withhold its data (observations_withdrawn or withdrawal_check_failed), and the part then states no figure. (enum property replaced by openapi-typescript)
       * @enum {string}
       */
      status: "definite";
    };
    PartCandidates:
      | {
          index: number;
          question?: string;
          sentence?: string;
          /** @description The part's sentence as tokens, in order. Their texts concatenate to the part's sentence. A part whose engine answer states no sentence plan has none. */
          tokens?: components["schemas"]["Token"][];
          /** @description Everything the part names, in no order. Each node a token of the sentence holds is a name, and so is what the sentence leaves out. A source the question asks and the source the part serves are two names, even where they are one node. */
          names?: components["schemas"]["Name"][];
          steps?: components["schemas"]["AnswerStep"][];
          assumptions?: components["schemas"]["Assumption"][];
          departures?: components["schemas"]["Departure"][];
          coverage?: components["schemas"]["Coverage"];
          members?: components["schemas"]["Members"];
          /** @description At most 6 per part, or 10 in an answer of one part. */
          candidates: components["schemas"]["Candidate"][];
          candidates_total: number;
          preview?: components["schemas"]["PartPreview"];
          warnings?: components["schemas"]["Warning"][];
          partial?: boolean;
          alternatives?: components["schemas"]["AlternativeList"];
          /** @description true on a part where a cap cut the list of alternatives. */
          alternatives_truncated?: boolean;
          /**
           * @description discriminator enum property added by openapi-typescript
           * @enum {string}
           */
          status: "candidates";
        }
      | {
          question: string;
        }
      | {
          sentence: string;
        };
    PartNoData: {
      index: number;
      question?: string;
      /** @description The reading DFO elected, which the part's sentence and tokens state and which holds no data at the scope asked. Absent when no reading was elected. */
      dataset?: components["schemas"]["DatasetRef"];
      /** @description The ids of the answer's guides that apply to the part's dataset, most specific first. Each is among the answer's guides. Absent when the request asked for no guides or none applies. The list can be incomplete, and absent though a guide applies, while the guide index is unavailable or partial, so a short or absent list does not show that no other guide exists. */
      guides?: string[];
      sentence: string;
      /** @description The part's sentence as tokens, in order. Their texts concatenate to the part's sentence. A part whose engine answer states no sentence plan has none. */
      tokens: components["schemas"]["Token"][];
      /** @description Everything the part names, in no order. Each node a token of the sentence holds is a name, and so is what the sentence leaves out. A source the question asks and the source the part serves are two names, even where they are one node. */
      names: components["schemas"]["Name"][];
      steps?: components["schemas"]["AnswerStep"][];
      assumptions?: components["schemas"]["Assumption"][];
      departures?: components["schemas"]["Departure"][];
      coverage?: components["schemas"]["Coverage"];
      members?: components["schemas"]["Members"];
      preview?: components["schemas"]["PartPreview"];
      /** @description The refusal of a no_data part states the count of readings DFO elected in params.elected_count and in its detail, and its alternatives give the edits that change that reading. */
      refusal: components["schemas"]["Refusal"];
      warnings?: components["schemas"]["Warning"][];
      partial?: boolean;
      alternatives?: components["schemas"]["AlternativeList"];
      /** @description true on a part where a cap cut the list of alternatives. */
      alternatives_truncated?: boolean;
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      status: "no_data";
    };
    PartUnsupported: {
      index: number;
      question?: string;
      sentence?: string;
      /** @description The part's sentence as tokens, in order. Their texts concatenate to the part's sentence. A part whose engine answer states no sentence plan has none. */
      tokens?: components["schemas"]["Token"][];
      /** @description Everything the part names, in no order. Each node a token of the sentence holds is a name, and so is what the sentence leaves out. A source the question asks and the source the part serves are two names, even where they are one node. */
      names?: components["schemas"]["Name"][];
      steps?: components["schemas"]["AnswerStep"][];
      assumptions?: components["schemas"]["Assumption"][];
      departures?: components["schemas"]["Departure"][];
      coverage?: components["schemas"]["Coverage"];
      members?: components["schemas"]["Members"];
      preview?: components["schemas"]["PartPreview"];
      /** @description The refusal of a no_data part states the count of readings DFO elected in params.elected_count and in its detail, and its alternatives give the edits that change that reading. */
      refusal: components["schemas"]["Refusal"];
      warnings?: components["schemas"]["Warning"][];
      partial?: boolean;
      alternatives?: components["schemas"]["AlternativeList"];
      /** @description true on a part where a cap cut the list of alternatives. */
      alternatives_truncated?: boolean;
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      status: "unsupported";
    };
    /** @description The Studio offer. With route true in the request the answer and the interpretation event have it, so the website can move to the Studio early. probability is the router's when it gives one. Without it, mode is the engine's. */
    Route: {
      mode: ("auto" | "offer") | (string & {});
      probability?: number;
    };
    OpenAxis: {
      axis: string;
      /** @description Up to 10 values. */
      values: components["schemas"]["OpenAxisValue"][];
      /** @description The number of values. */
      distinct: number;
      /** @description The number of variables that state nothing on this axis. */
      unstated: number;
      /** @description true when a build sums the variables over this axis into one complete series, because the axis is a code system summed over and the dataset reads an observation it holds no row for as zero. false on any other axis, such as a netting basis, whose values are different measures, and where a variable with no rows refuses the sum. */
      summable: boolean;
      /** @description true on an axis the definition binds to several codes, or to one code and those below it. Absent on an axis the definition leaves open. With summable true, an aggregate step directly over the dataset takes the axis in its by, for a line for each code. A level there cannot lie above a bound code. */
      bound?: boolean;
    };
    EntityAxis: {
      /** @description The role, such as provider, recipient or place. */
      role: string;
      /** @description How many entities the dataset holds on the role. On provider and recipient it leaves out the group totals published beside their members and counts the residual members, such as unallocated by country, whose rows a download keeps. null when the answer could not count them. */
      members: number | null;
    };
    OpenAxisValue: {
      value: string;
      count: number;
    };
    /** @description The licence of the source a definite part serves, so a reader sees it before any build. */
    Licence: {
      label: string;
      /** Format: uri */
      url: string;
    };
    DatasetRef: {
      id: components["schemas"]["SpecId"];
      href: string;
    };
    /** @description A stretch of the part's sentence. A text token holds the words between the names. Any other token holds words that name something, and that thing is also among the part's names. */
    Token: {
      /** @description What the token's words are, such as text, measure, place, provider, recipient, period, slot, source, unit or method. */
      kind: string;
      /** @description The token's words, as the sentence states them. */
      text: string;
      /** @description The graph node the token's words name, readable at GET /v2/graph/node and GET /v2/graph/node/detail. A provider, recipient or place token holds the entity, or the group's published total when the publisher states one. Words that name a group's members hold the group's published total, else the group. A measure token holds the measured property of the dataset's shape. Two measures can share a measured property, so the dataset id identifies the measure and this node does not. A slot token holds the value the slot binds, or the group a set of values was drawn from, and its `about` names the slot. A source, unit or method token holds the facet's value. A text or period token has no node, nor has a slot bound to a literal or to a set with no group, nor a measure whose shape asserts no measured property, nor words that name the members of a group the graph holds no node for. Any other provider, recipient, place, source or unit token with no node is a name DFO could not resolve. */
      node?: components["schemas"]["NodeId"];
      /** @description Where the words came from. asked marks words the question's reading bound, assumed a value DFO chose, and provider_reported a source whose table is the provider's own report of its flows (the account of the source). A measure token is asked where the part offers no other count of the flow, or where the request named, for each count it offers (each `measure` alternative of axis `what`), a value that sets the measure apart from that count ("commitments" names a commitment, which gross disbursements are not). It is assumed where DFO elected it among them. A text token has no origin. */
      origin?: ("asked" | "assumed" | "provider_reported") | (string & {});
      /** @description The binding the token's words state, as `axis:property`. */
      about?: string;
      /** @description The stretch of the sentence the token sits in. heading states what the part reads; byline its latest year, unit, source and a bound method; coverage the count of parts answered; departure one way the answer departs from the question; assumption the clause naming what the answer assumed. A reader styles each segment as a block. */
      segment: ("heading" | "byline" | "coverage" | "departure" | "assumption") | (string & {});
    };
    /** @description One thing the part names. A publisher code is a code name; anything else is a node name. */
    Name:
      | {
          /** @description What the name is, such as measure, place, provider, recipient, period, slot, source, unit or method. */
          kind: string;
          /** @description The graph node named, readable at GET /v2/graph/node and GET /v2/graph/node/detail, under the rules of a token's node. Each member of a group and each later member of a set that words name has a name of its own. Absent for words that name no node (a period, a literal) and for a name DFO could not resolve. */
          node?: components["schemas"]["NodeId"];
          /** @description The words that name it, where the question or the sentence states them, else the node's label. */
          label: string;
          /** @description How the part came to name it, in the values a token's origin uses and two more. asked marks what the question named, served the source the part reads, assumed a value DFO chose, excluded a source the question's words excluded, and provider_reported a served source whose table is the provider's own report of its flows. A measure is asked where the part offers no other count of the flow, or where the request named, for each `measure` alternative of axis `what` the part offers, a value that sets the measure apart from it. It is assumed where DFO elected it among them. A source the question asks is asked, and the source the part serves is served beside it, even where both are one node. */
          origin:
            ("asked" | "served" | "assumed" | "excluded" | "provider_reported") | (string & {});
          /** @description The binding the name states, as `axis:property`. */
          about?: string;
          /** @description The group whose members the part reads in its place, on the name of each member, where the part expands a named group ("the 7 Group of Seven members"). The group is named by its graph node or, where the graph has none, by its membership registry id (groups/OECD.DAC), which GET /v2/graph/node, its detail and its members read as a node. Absent on a member of a set the question named one by one, and on a group read as the total its dataset publishes. */
          member_of?: components["schemas"]["NodeId"];
          /** @description The group a name's node is the published total of, on the name of the total a dataset publishes for a group the part resolved ("DAC countries, total" for DAC countries). The group is named by its graph node or, where the graph has none, by its membership registry id (groups/OECD.DAC), which GET /v2/graph/node, its detail and its members read as a node. Where the dataset publishes the total under the group's own node, as for the Group of Seven, total_of is that node, as it is on a total no group names, the whole population of its side ("Official Donors, Total"). The total stands for the group's members, so it is not one of the parties the part counts. Absent on every other name. */
          total_of?: components["schemas"]["NodeId"];
        }
      | {
          /** @constant */
          kind: "code";
          /** @description A publisher's series code for the part's data, as the publisher prints it. */
          text: string;
          /** @description true when the part's data is the series the publisher files under this code and no other, so a question naming the code and its publisher accepts this answer. */
          exact: boolean;
        };
    Assumption: {
      /** @description A client that does not know the code shows detail. */
      code: string;
      about?: string;
      /** @description The value assumed, in the shape x-assumption-codes gives its code, else a string. */
      value?: unknown;
      detail?: string;
      /** @description The edit that clears the assumption. Absent where no edit of the definition clears it, such as a declared default of a slot of the measure, which a new question changes, or a place scope with no place to clear. */
      edit?: components["schemas"]["Edit"];
    } & unknown;
    Departure: {
      /** @description A client that does not know the code shows detail. */
      code: string;
      about?: string;
      /** @description What the question asked, in the shape its code gives. */
      asked?: unknown;
      /** @description What the part serves in its place, in the shape its code gives. */
      served?: unknown;
      detail?: string;
      /** @description The edit that clears the departure. Absent where no edit of the definition clears it, such as modelled values, an operation DFO does not run, years the conversion tables of the dataset's unit lack or a closest match, which a new question changes. */
      edit?: components["schemas"]["Edit"];
    } & unknown;
    /** @description A scope option, by its id and, where the part's choice lists it, its label. */
    ScopeOptionRef: {
      /** @description The option's id, in the grammar limits.scope_option_id states. */
      id: string;
      label?: string;
    };
    /** @description One computation the question asks for over the part's data. Search does not perform it. The part answers with the data it needs. */
    AnswerStep: {
      verb:
        | ("rank" | "aggregate" | "growth" | "share_of" | "explain" | "forecast" | "report")
        | (string & {});
      /** @description The words that ask for the computation, such as top 5 donors. One line, with no control characters or line separators, and not blank. */
      phrase: string;
      /** @description The axis the computation runs across. Absent when the verb names none, as explain does. */
      over?: ("place" | "origin" | "destination" | "category" | "year") | (string & {});
      /** @description The year a forecast projects to, such as 2050. Only a forecast has it. */
      period?: number;
    };
    Members: {
      count: number;
      items?: components["schemas"]["LabelledNode"][];
      exact?: boolean;
      /** @description How many variables a build of the dataset serves, 1 for a single series. Absent where the answer could not settle which variables the dataset holds. count is how many members carry observations at the part's places. */
      served?: number;
      digest?: string;
    };
    LabelledNode: {
      id: components["schemas"]["NodeId"];
      label: string;
    };
    /** @description A place that a warning names. years are the calendar years of its figures that the warning is about, on a warning of figures known to differ from their publisher's own. */
    PlaceWithYears: {
      id: components["schemas"]["NodeId"];
      label: string;
      years?: number[];
    };
    /** @description from and to are calendar years. For a series of months or quarters they are the years of its first and last period, and preview.period, on a part that has a preview, states the latest period. */
    Coverage: {
      /** @description How the footprint was counted. exact counts the observations in the years served, so from and to are the years the data holds; breadth counts the dimensions the data spans, so from and to bound the years without stating each; bare could not count. */
      kind?: ("exact" | "breadth" | "bare") | (string & {});
      /** @description The number of places the rows are about, which for a flow are its recipients. Providers are not places, and entity_axes counts them where a part leaves them open. A version counts the places its rows hold, and leaves it out where the rows name no place, as those of providers alone. A part states the same number for its dataset, and leaves it out where only a build can count it, as with several places, a group, or every place. */
      places?: number;
      from?: number | null;
      to?: number | null;
      /** @description The number of series. A part counts one per variable and combination of entities it serves, and leaves the count out when it is not known. A version counts one per line of its rows, as its series_total does. */
      series?: number;
      rows?: number;
      rows_exact?: boolean;
      /** @description One item per run of years: "2024 (projected)" for a run left out, "2025 (partial, served)" for a run the read drew, and "1992 to 2023 (latest year of 675 series)" for the series whose own latest year falls before the year a latest answer heads with or a latest version serves. A version of a definition with party_totals left_out does not count the group totals. Series are counted where the variables are observed by provider or recipient. A version of a variable observed at places, or one that joins several source tables, does not count them. */
      held_back?: string[];
      /** @description The runs of years held_back states in words, one per run, in the same order. The phrase for the series whose own latest year falls before a latest answer's year is no run and has no entry. A version stored without this member states nothing about its years, which can include partial or projected ones. */
      held_back_runs?: {
        start_year: number;
        end_year: number;
        /** @description true for years the source has reported only in part, false for projected years after the newest actual year. */
        partial: boolean;
        /** @description true when the request's window opted in and these years are in the answer. */
        served: boolean;
        /** @description The provenance that marks or continues these years. */
        source: components["schemas"]["NodeId"];
        /** @description The name of that source. Absent when it has none. */
        source_name?: string;
        /** @description How much of start_year the source has reported, of a run of partial years. Absent on a part, for projected years, and when it is not known. */
        reported_share?: {
          /** @description What the share is of. value is the reported amount, series the number of series with a figure. */
          basis: ("value" | "series") | (string & {});
          /** @description The share, 0.12 for 12%. Above 1 where start_year already exceeds the year before. */
          share: number;
          /** @description The year compared with, the one before start_year. */
          against: number;
        };
      }[];
      gaps_known?: boolean;
      /** @description The calendar years the part's series hold data in, whatever window the part reads, so a part of one year states the other years it could read. Years left out as partly reported or projected (held_back) are not among them, nor are years a unit conversion leaves out. Absent on a version, and on a part whose years are not known. */
      years_with_data?: {
        /** @description The first year with data. */
        from: number;
        /** @description The last year with data. */
        to: number;
        /** @description The years between from and to with no data, in order, empty when there are none. A year in which a monthly or quarterly series has any period with data is no gap. Absent only when gaps_known is false, where some years between from and to may have no data. */
        gap_years?: number[];
      };
      /** @description How many members of each side the question left open hold data in each of up to three calendar years, newest first, so that a latest answer can say what the years beside its own cover. A newest year with far fewer providers than the one before it may still be reported. A year counts the members the part's variables have at its places, also one with no data in the years the part names, and a year beside the part's own in which the dataset has any other member there, or may have one, is left out. Where the question names a unit or a method, the dataset is its data in them. A member whose rows a unit conversion leaves out in a year, for want of a price deflator or a currency of its own, does not count there. Each year is counted as entity_axes counts members, without the group totals a source publishes beside them. A side with nothing but totals in a year counts the totals. For a part that names years they end at the newest of those with data. A year with no known member is left out, so no count is 0, and so is one in which a unit conversion has no exchange rate for a member or the preview found other data than the coverage the counts are read from. The list is absent where the question names every side, where the measure has none, where the check of its places did not finish, where a table of a combined dataset has members that are not known, where the question names a unit or a method of a combined dataset, where the effect of a unit conversion on the rows is not known, where the part's figures are withheld, and on a version. */
      recent_years?: {
        year: number;
        /** @description The providers with data in the year. Absent where the question names them, and where none is known in the year. */
        providers?: number;
        /** @description The recipients with data in the year. Absent where the question names them, and where none is known in the year. */
        recipients?: number;
      }[];
    };
    Candidate: {
      dataset: components["schemas"]["DatasetRef"];
      sentence?: string;
      /** @description Why the part offers this reading, as a code. name_ambiguous: a name in the question, of a place or a sector, has several meanings, and this is one of them, so the choice is the user's. structural: it differs from the first reading only in a stat type, price basis or denominator the question leaves open. nominated: another reading of the question's words. twin: an equal series of the first reading, which has no data. direction: the same reading with the place on the other side of the flow, where the question gives no direction. breakdown: the same measure split another way, or an exchange rate into another currency the question names or can mean. Absent on the reading DFO ranks first, except with name_ambiguous, which every candidate of its part has. A client that does not know the code reads the sentence. */
      reason?: string;
      assumptions?: components["schemas"]["Assumption"][];
      warnings?: components["schemas"]["Warning"][];
    };
    /** @description The latest reading of the one series a definite part serves. It is absent when the part serves more than one series, or when that number is not known. It is also absent when the answer read no observations, read a cut list of the part's series, or found no point in the one it read, so a part whose coverage.series is 1 can have no preview. */
    PartPreview: {
      label?: string;
      period: string;
      value: number | null;
      unit?: string;
    };
    Refusal: {
      /** @description A code the client does not know is read by its action, and by its status where it has none. */
      code: string;
      action: components["schemas"]["Action"];
      /** @description A no_data refusal states the count of readings DFO elected, such as "DFO elected 3 readings and none has data at Kenya." It ends "No other dataset serves this." when no dataset can serve the request. With rate_coverage_gap it states what the conversion lacks, at constant prices the base years that work or that none does, and, for a stored dataset whose own years lack a rate, the years that convert. */
      detail?: string;
      /** @description The values the refusal names, for code. A no_data refusal carries elected_count where DFO counted the readings it elected; detail states the same count in words. */
      params?: {
        /** @description The readings DFO elected for a no_data part. */
        elected_count?: number;
        /** @description With rate_coverage_gap, what the conversion lacks: rate_missing, deflator_missing, base_year_projected or currency_unmapped. */
        cause?: string;
        /** @description With rate_coverage_gap at constant prices, every base year at which the same rows convert, as ascending spans of first and last year. Empty where none does, as for a dataset whose own years lack a rate. detail names the nearest to the one asked. */
        base_years?: {
          from: number;
          to: number;
        }[];
      };
      pointer?: string;
      retry_after?: number;
      alternatives?: components["schemas"]["AlternativeList"];
      next?: components["schemas"]["NextRequest"][];
    };
    Warning: {
      /** @description A client that does not know the code shows detail. */
      code: string;
      /** @description How much the warning weighs. A severity the client does not know reads as warn. */
      severity: ("info" | "warn" | "degraded") | (string & {});
      /** @description The caution in words, for a reader of the figures, who can be shown it as it stands. Of a derived version it names no step and no input of the definition, which params do. It gives at most five places or donors by name, with the count of the others, and an input by what it measures. */
      detail?: string;
      /** @description The values a warning names, such as the version and expires_at of not_kept, or the label of the matched measure of loose_match. Under x-warning-codes. */
      params?: Record<string, never>;
      /** @description The dataset the warning is about, where it is about one, such as the dataset whose rows date_coverage_partial says do not cover the years asked. */
      dataset?: components["schemas"]["DatasetRef"];
      /** @description Of a derived version, the names of its inputs that carry this caution, which it passes on. The step and input in params are then names in the definition of that input. Absent where the caution is of the version's own build. */
      inputs?: string[];
    } & (unknown &
      unknown &
      unknown &
      unknown &
      unknown &
      unknown &
      unknown &
      unknown &
      unknown &
      unknown &
      unknown &
      unknown &
      unknown &
      unknown &
      unknown &
      unknown);
    /** @description One object serves a part, a refusal and a 422 problem, split by relation. Every relation has a closed set of members, which its branch of this schema lists. Choosing an alternative with a dataset costs nothing more, as for a candidate. Every alternative that edits has its base. A client leaves out an alternative whose relation it does not know. */
    Alternative:
      | components["schemas"]["AlternativeMeasure"]
      | components["schemas"]["AlternativeRelated"]
      | components["schemas"]["AlternativeNearest"]
      | components["schemas"]["AlternativeAlternate"]
      | components["schemas"]["AlternativeScope"]
      | components["schemas"]["AlternativeEdit"];
    /** @description Another measure of the same subject. At most 3. */
    AlternativeMeasure: {
      /** @constant */
      relation: "measure";
      label: string;
      /** @description The axis it differs on. */
      axis?: string;
      /** @description The measure's definition text. */
      about?: string;
      dataset: components["schemas"]["DatasetRef"];
      rows?: number;
      rows_exact?: boolean;
    };
    /** @description Another member of the same group of measures that has data at every place. At most 5. */
    AlternativeRelated: {
      /** @constant */
      relation: "related";
      label: string;
      /** @description The group's name. */
      reason?: string;
      about?: string;
      dataset: components["schemas"]["DatasetRef"];
    };
    /** @description On a no_data part, a nearest reading that has data. At most 3. */
    AlternativeNearest: {
      /** @constant */
      relation: "nearest";
      label: string;
      sentence?: string;
      /** @description The axis relaxed. */
      axis?: string;
      dataset: components["schemas"]["DatasetRef"];
    };
    /** @description On a no_data part, the one other reading that has data. At most 1. */
    AlternativeAlternate: {
      /** @constant */
      relation: "alternate";
      label: string;
      sentence?: string;
      reason?: string;
      dataset: components["schemas"]["DatasetRef"];
    };
    /** @description An option on a scope axis, such as unit, flow_scope or source. At most 6 an axis on the unit and source axes. A rule axis (sector, region, measure_basis, flow_scope, donor, recipient) lists every option it offers. The active option of every axis is listed with active true, and an option that cannot serve has available false and its reason. An available option that is not active has its edit. The unit axis lists the unit the part serves, active, then each other unit its binding can serve, in this order. They are the other price basis in the served currency where a conversion reaches it, each definition of the measure counted in another unit, and the national currency of each entity the part binds at each price basis that currency converts. A price or currency option's edit sets unit (currency, prices, and at constant prices the conversion's default base year inside the currency's base years), and its years are the years the conversion serves where they are fewer than the part's. A part with no other unit lists no unit option. The sources of a part are scope alternatives on the source axis. An available source that is not active has its edit, or its dataset where reading from it changes the family, measure or shape. The way back to the default source is the edit of the part's source departure. */
    AlternativeScope: {
      /** @constant */
      relation: "scope";
      axis: string;
      label: string;
      /** @description The option's id on a rule axis, the same on every part, in the grammar limits.scope_option_id states. A carried entry's option_id and an edit's options name it. */
      id?: string;
      node?: components["schemas"]["NodeId"];
      active: boolean;
      /** @description On the active option of a rule axis or of the unit axis, what settled it. asked is the question's words or a switch, carried an entry carried from an earlier turn, assumed the axis's default rule, and held the option a described dataset has. On the unit axis, asked means the question's words fixed the price basis, as "in current dollars" or "in constant 2015 dollars" do; a currency alone, as in "in euros", leaves the price basis open, so the unit is assumed, or held on a described dataset. */
      settled_by?: ("asked" | "carried" | "assumed" | "held") | (string & {});
      /** @description On the active option of a rule axis settled by an entry made for a concept, such as health, that concept. */
      concept?: string;
      available: boolean;
      /** @description Why the option cannot serve. On a rule axis, the answer's scope reason (provider_not_offered, imputed_coverage, basis_not_published, residuals_need_summed_region, conflicts_with, option_not_covered, contributions_counted, multilateral_destination, part_outside_whole, coverage_unknown or source_excluded), or, for an option that the options form of POST /v2/datasets refuses, the cause of that refusal, such as option_not_applicable, else its code, such as no_family, pinned_variable or placement_error. On a greyed source, why it offers no request (source_excluded, role_not_published, no_counterpart, not_declared, measure_not_published, facet_not_available, no_data or mint_failed). On a unit or source switch that POST /v2/datasets refuses, the code it answers: dataset_unknown, request_invalid, edit_changes_shape, placement_error, no_family, pinned_variable, requested_option_unavailable, invalid_role_ref, service_unavailable or rate_coverage_gap. There, rate_coverage_gap is a currency without a rate in some year of a dataset of the latest year, which POST /v2/datasets stores and a build refuses, requested_option_unavailable is a slot code or facet value the release does not hold, invalid_role_ref a role member the graph has no node for or whose kind the role does not take, and service_unavailable a check the graph did not answer, so asking again can offer the switch. Only POST /v2/search/resolve sends the identity rules' category (such as schema_violation or reversed_range) as the reason, for a source or option whose definition the identity rules refuse. */
      reason?: string;
      /** @description The reason's parameters. On a rule axis: why for provider_not_offered (such as constant_prices), with slot where why is slot_not_served and pointer where why is composite_not_servable; source for source_excluded; dataset for basis_not_published and contributions_counted; destination for multilateral_destination; total, the group total, for option_not_covered and coverage_unknown on a donor or recipient option, with outside, the members it leaves out, for part_outside_whole; and entry and cause for conflicts_with. On a unit or source switch that POST /v2/datasets refuses, cause, which only POST /v2/search/resolve sends: shape or family for edit_changes_shape, the identity rules' category for placement_error, no_change, unit_not_clearable or party_totals_not_clearable for request_invalid, and rate_missing for rate_coverage_gap. On the unit axis, unit states the option's unit. */
      params?: {
        /** @description The unit a unit-axis option serves, the active one included: the definition's unit member (currency, prices and, at constant prices, base_year) and the noun its label is built from, such as US dollars. The label is "Current {noun}" at current prices and "Constant {base_year} {noun}" at constant prices. Absent where the label is not built from them: a definition of the measure counted in another unit, labelled by that definition, and a served unit whose currency or price basis the part does not state, labelled by its own name. */
        unit?: {
          currency: string;
          prices: ("current" | "constant") | (string & {});
          base_year?: number;
          noun: string;
        };
      } & {
        [key: string]: string;
      };
      /** @description The years a partial option covers, as closed spans of first and last year. Absent when the option serves every year the part asks for or none. On a source it is one span, from the first to the last year it has data among those the part asks for. */
      years?: [number, number][];
      /** @description On a unit option, the years in which the dataset has rows and the conversion tables have no exchange rate the option reads, as closed spans of first and last year. The edit then also sets the window to years. Absent when every such year has its rates, as at current prices in the currency the rows are in, which reads none. */
      years_without_rate?: [number, number][];
      /** @description What sets the figures of the option apart from the part's: the measure where it is another, and on a source, what of a provider's aid it counts where that is not what the part counts, such as bilateral flows only. */
      about?: string;
      /** @description Codes for how its numbers differ beyond the measure, such as overlapping_reporters or concept_narrower. For the source the part serves these codes are also its warnings. */
      caveats?: string[];
      edit?: components["schemas"]["Edit"];
      /** @description On an available source that is not active, where reading from it changes the family, measure or shape, the dataset that reads from it. A source alternative carries one of edit and dataset. */
      dataset?: components["schemas"]["DatasetRef"];
    };
    /** @description A ready edit or a new question, in a refusal or a 422 problem. No separate cap. A unit choice that names a role's currency is an ask, because a definition's unit states a fixed currency. */
    AlternativeEdit:
      | {
          /** @constant */
          relation: "edit";
          label: string;
          node?: components["schemas"]["NodeId"];
          edit?: components["schemas"]["Edit"];
          /** @description A new question, the body of POST /v2/search/resolve. */
          ask?: components["schemas"]["AnswerRequest"];
        }
      | unknown
      | unknown;
    /** @description The other things DFO could serve. Candidates mean DFO did not choose. Alternatives mean DFO chose, or found nothing. The caps per relation are measure 3, related 5, nearest 3, alternate 1 and scope 6 an axis on the unit and source axes. A rule axis is not capped. alternatives_truncated is true where a cap cut the list. */
    AlternativeList: components["schemas"]["Alternative"][] &
      (unknown & unknown & unknown & unknown);
    /** @description An edit of a stored dataset, the body of POST /v2/datasets with base. options switches scope options on with no model call. Every axis the options do not name keeps the option the base has, and is re-elected as a default is when that option conflicts with a switched one. set and clear then apply to the result. set merges roles and facets by key and replaces shape, window, unit, open_roles and party_totals whole. clear returns the roles, open roles or facet axes it names to unstated. Any member may be absent, and an edit with none answers 400 request_invalid. An edit whose result is the base itself answers the base with 200. A set shape of another measure, and a changed edit of a base stored without a family that the taxonomy has families for, answer 422 edit_changes_shape. An option the base's axes do not offer, or one that cannot serve, answers 422 requested_option_unavailable, with the cause option_not_applicable for options the base's definition cannot take together, and two that conflict 422 conflicting_requested_options. whole asks for the base's whole on one axis, with no model call, and goes with base alone. An edit with whole and options, set or clear answers 400 request_invalid. An unknown base, an unmapped ops_ id among them, answers 404 dataset_unknown. A derived base, or one whose definition the service does not read, answers 400 request_invalid at /base in every edit form, whole included. */
    Edit:
      | {
          base: components["schemas"]["DatasetOrOldId"];
          whole?: components["schemas"]["EditWhole"];
          /** @description Scope option ids to switch on, at most one an axis, such as flow_scope:inclusive or measure_basis:gross. A scope alternative's id names one. */
          options?: string[];
          set?: components["schemas"]["DefinitionSet"];
          clear?: components["schemas"]["EditClear"];
        }
      | unknown
      | unknown
      | unknown
      | unknown;
    /** @description The base's whole on one axis, the same figure with every other choice of the base kept. flow_scope widens to the option that counts every stream the base counts, such as bilateral and multilateral aid together, for the donors the base has. A flow side (donor, recipient) widens to its published total or its members summed, so donor is the axis for every provider. option names an option the axis offers as its whole or in its place, and its absence the whole the axis declares. A whole the base does not have answers 422 requested_option_unavailable or conflicting_requested_options with a cause, such as part_is_whole, whole_ambiguous, not_a_whole, part_outside_whole, option_not_covered, option_not_applicable, coverage_unknown, axis_absent or whole_moves_<axis>, and as alternatives an edit for each whole the base has in its place. */
    EditWhole: {
      axis: ("flow_scope" | "donor" | "recipient") | (string & {});
      /** @description An option on axis, such as flow_scope:inclusive on flow_scope or donor:members on donor. */
      option?: string;
    };
    /** @description The whole an edit with whole minted, on the response of POST /v2/datasets only. kind is option for a flow_scope option counting every stream the base counts, published_total for a side's published total, and sum_of_members for a side left open and summed over its members. rebind is the side option a flow_scope whole takes beside option, such as DAC2a's total ODA to all recipients, absent where no side moves. */
    DatasetWhole: {
      axis: ("flow_scope" | "donor" | "recipient") | (string & {});
      kind: ("option" | "published_total" | "sum_of_members") | (string & {});
      option: components["schemas"]["LabelledOption"];
      rebind?: components["schemas"]["LabelledOption"];
    };
    /** @description A scope option id with its label. */
    LabelledOption: {
      id: string;
      label: string;
    };
    /** @description Paths to return to unstated. A path is roles.<role>, open_roles.<role> or facets.<axis>, such as roles.recipient or facets.provenance. A role is named in the grammar of a definition's role names (DefinitionBase_roleName), so it may hold a slash, a hyphen, a dot or any letter, and is matched in its NFC form. A facet axis is ASCII letters, digits and underscores. */
    EditClear: (string | unknown | unknown)[];
    /** @description A question, parts, or a base. route is accepted on a question body only, and a parts or base body that sends it answers 400 request_invalid. A base returns a one-part answer that describes that dataset, with no model call and no spend reservation, metered as read-heavy. A base with text answers 400 request_invalid at /text. The parts' texts and member phrases together hold at most 2,000 characters, and more answers 400 request_invalid at /parts. */
    AnswerRequest:
      | {
          question: string;
          route?: components["schemas"]["RouteRequest"];
          skip_cache?: components["schemas"]["SkipCacheRequest"];
        }
      | {
          /** @description At most 6 parts, or 32 when every part has a code. */
          parts: components["schemas"]["AnswerPartRequest"][];
          context?: components["schemas"]["AnswerContext"];
          skip_cache?: components["schemas"]["SkipCacheRequest"];
        }
      | {
          base: components["schemas"]["DatasetOrOldId"];
          skip_cache?: components["schemas"]["SkipCacheRequest"];
        };
    /** @description The conversation the parts are asked in. The engine reads it as the parsed door of /v1/search/resolve reads the same members. */
    AnswerContext: {
      /** @description The user's own message for the turn, as written. On a body of one part, the scope words it states, such as bilateral, excluding multilateral, net, gross, grant equivalent or commitments, become explicit scope entries and total a total intent, read in place of the part's text. A body of several parts reads each part's own text. Absent reads the part's text. */
      user_message?: string;
      /** @description The scope entries the conversation settled earlier, oldest first. Each attaches to the parts that settle its axis, and an entry made for a concept only to a part asking for that concept. An entry the message states on the same axis wins, and a part leaves out an entry it cannot take. */
      carried_entries?: components["schemas"]["CarriedEntry"][];
    };
    CarriedEntry:
      | {
          /** @description The axis the entry settles. */
          axis:
            | ("sector" | "region" | "measure_basis" | "flow_scope" | "donor" | "recipient")
            | (string & {});
          /** @description The option asked for. Its prefix is the axis. */
          option_id: string;
          provenance: "carried" | (string & {});
          /** @description The concept the entry was made for, such as health, so it attaches only to a part asking for that concept. Absent when the axis has no concept. */
          concept?: string;
          /** @description Where the entry was read or switched. Optional, since a carried entry is weighed by axis, option and concept alone. */
          origin?:
            | {
                /** @constant */
                kind: "text";
                /** @description The words, as written. */
                text: string;
                start: number;
                end: number;
              }
            | {
                /** @constant */
                kind: "choice";
                /** @description The scope choice the switch was made on. */
                choice_id: string;
              };
        }
      | {
          /** @constant */
          axis?: "sector";
          option_id?: unknown;
        }
      | {
          /** @constant */
          axis?: "region";
          option_id?: unknown;
        }
      | {
          /** @constant */
          axis?: "measure_basis";
          option_id?: unknown;
        }
      | {
          /** @constant */
          axis?: "flow_scope";
          option_id?: unknown;
        }
      | {
          /** @constant */
          axis?: "donor";
          option_id?: unknown;
        }
      | {
          /** @constant */
          axis?: "recipient";
          option_id?: unknown;
        };
    AnswerPartRequest: {
      /** @description The measure in words. Places, years, units and sources go in their own members. */
      text: string;
      separate?: boolean;
      /** @description The roles the part asks for member by member, one series each. A role named in neither entities nor open_roles reads as the total over that role. Name creditor and debtor for debt, and provider and recipient for everything else. provider and creditor open one side, as recipient and debtor do, and two words for one side answer 400 request_invalid. Answers and definitions keep provider and recipient. */
      open_roles?: (("provider" | "recipient" | "creditor" | "debtor") | (string & {}))[];
      /** @description The places and parties the part names, in the order the words name them. */
      entities?: {
        /** @description The entity as written. A sentence quotes it. */
        text: string;
        /** @description Pins the entity. Name resolution is skipped. */
        node?: components["schemas"]["NodeId"];
        /** @description The entity's name where the words could name more than one and no node pins it. Not allowed beside node. */
        name?: string;
        /** @description creditor and debtor are the debt-flow words for the provider and recipient sides. The engine reads them as those axes, skips the direction check, and echoes the word in the sentence. They are request words only, and answers and definitions keep provider, recipient and place. */
        role?: ("provider" | "recipient" | "place" | "creditor" | "debtor") | (string & {});
        /** @description true asks for the members of the set the words name, one series each. */
        members?: boolean;
        /**
         * @description true marks an entity the question leaves out, as in ODA to Africa excluding Egypt or ODA to Nigeria excluding the World Bank. An organisation that publishes a source, such as the World Bank, leaves that source out of the answer, with no warning. Any other entity, a place included, is not subtracted. The part resolves without it, and the answer carries a query_qualifier_dropped warning naming it.
         * @default false
         */
        exclude?: boolean;
      }[];
      /** @description The years in words, such as 2022, 2015 to 2020, since 2010, until 2015, latest or last 5 years. before 2016 ends at 2015. */
      time?: string;
      /** @description The unit in words, such as constant 2022 US dollars. */
      unit?: string;
      sources?: (
        | {
            text?: string;
            node?: components["schemas"]["NodeId"];
            /** @description true leaves the source out. */
            exclude?: boolean;
          }
        | unknown
        | unknown
      )[];
      /** @description A publisher series code. The part then reads that code's series. A part whose text writes nothing beside the code, whose qualifiers all apply, and whose code's series admit one reading answers that series and reads no quantity. Any other part with a code reads its quantity as quantity states. */
      code?: string;
      /** @description The computations the question asks for over the part's data, as a part's steps return them. */
      steps?: components["schemas"]["AnswerStep"][];
      /** @description The form the measure is asked in, such as per person or as a share. base goes only with rate or share, and scale only with per_head_base; any other pairing answers 400 request_invalid with pointer /parts/N/quantity/form. */
      quantity?: {
        form: ("per_person" | "per_head_base" | "per_area" | "rate" | "share") | (string & {});
        /** @description On rate and share, the quantity divided by, in words, such as GDP. Where the part's words do not ground the base, the part answers without it and carries a query_qualifier_dropped warning naming it. Two parts read no posted base and carry no warning: a part that answers its code's series and reads no quantity, as code states, and a part whose share_of step spans its whole measure takes its base from the step. */
        base?: string;
        /** @description On per_head_base, the count of people or events the measure is per, such as 1000 for per 1,000 live births. */
        scale?: number;
      } & (unknown & unknown);
      /** @description Words that narrow the measure, such as in fragile states. The engine binds each or answers with a query_qualifier_dropped warning. */
      qualifiers?: string[];
      /** @description The dimensions the part is broken down by, written without by, such as sex. */
      breakdowns?: string[];
      /** @description CRS purpose codes the part reads, three-digit sector or five-digit purpose codes. */
      purpose_codes?: string[];
    };
    /** @description true asks for the Studio offer. The answer then has route, and so has the interpretation event. A router that calls a model reserves its spend as every model call does. */
    RouteRequest: boolean;
    /** @description true asks for an answer computed afresh, without the memo or any cache of model calls, as the nightly eval needs. Only a first-party caller may send it. Any other caller that sends it answers 403 forbidden. */
    SkipCacheRequest: boolean;
    SseAccepted: {
      release?: components["schemas"]["ReleaseId"];
      trace_id?: string;
    };
    /** @description Has every part's question, and route when the request set route true, so the website can offer the Studio, or move to it on auto, before the parts arrive. */
    SseInterpretation: {
      parts: {
        index: number;
        question: string;
      }[];
      route?: components["schemas"]["Route"];
    };
    Dataset: {
      id: components["schemas"]["SpecId"];
      kind: ("base" | "derived") | (string & {});
      /** @description The title of the latest version of a base dataset. A derived dataset has none here, and each of its versions states its own title. */
      title?: string;
      /** @description The sentence of the latest version of a base dataset. A derived dataset has none here, and each of its versions states its own sentence. */
      sentence?: string;
      definition?: components["schemas"]["StoredDefinitionV2"];
      as_input?: components["schemas"]["DatasetAsInput"];
      /** @description How many variables the rows of latest_version have. With more than one, a line of the dataset has a row for each variable at a period, and a total over it adds them. Absent with no latest version, and where that version was stored without the count. */
      variables?: number;
      latest_version: components["schemas"]["VersionRef"] | null;
      /**
       * Format: date-time
       * @description The read time of the latest version's head observation, when the build that established it began reading its sources. A build of a stale dataset that returns the cv_ it already has advances it to that build's read time and clears the stale mark. The 24-hour and 7-day staleness windows run from it. A rebuild= request leaves it as it is.
       */
      checked_at?: string;
      /**
       * Format: date-time
       * @description When the definition expires, 12 months after its last_used_at, the latest of its creation, a version request, a component on it and the release of its last hold.
       */
      expires_at?: string;
      links: {
        versions: string;
        options?: string;
      };
      /** @description The whole the dataset sums. Every answer to a whole create ({base, whole}) has it, whether the dataset is new or stored already, and no other answer does. */
      whole?: components["schemas"]["DatasetWhole"];
    };
    /** @description What a calculation reads when the dataset is one of its inputs, by the rules that check the steps of a derive. It follows from the definition alone, so a dataset with no version has it too. A line is the rows that share a value in every key column. Absent for a dataset that no calculation can read, because no version of its definition can build or a definition under it is no longer stored. */
    DatasetAsInput: {
      /** @description The columns of the dataset by the word a step names each with, in the order of their names. A step that names any other column is refused. */
      columns: {
        /** @description The word that by and a filter of a step name the column with, such as recipient or crsPurpose. */
        name: string;
        /** @description What the column is to a step. key: the rows differ by it, one line for each member. A key that a filter cut to one member stays a key. single: the definition binds it to one member, which every row has. summed: the values add up its codes, and only an aggregate that reads the dataset directly can name it, which then has one line for each code. unstated: a provider or a recipient of the flow that the definition does not mention, which no step can name until an edit of the definition opens it. A value that the client does not know reads as a column that no step can name. */
        state: ("key" | "single" | "summed" | "unstated") | (string & {});
        /**
         * @description Present on a key that holds one member by definition, because the role behind it is bound to one or a filter cut it to one. The column stays a key, and leaving it out of a step's by adds up nothing. Absent on any other column, and on a key whose rows can hold more than one, such as the codes below one code.
         * @constant
         */
        one_member?: true;
      }[];
      /** @description The rows of a line. points: one for each period. span: one for all its periods, as after a growth. A value that the client does not know reads as points. */
      kind: ("points" | "span") | (string & {});
      /** @description Whether a value of the dataset stands for several periods, or was computed from one that does. The period of a row then says where its value comes from, such as the year of a line's highest value, and not which periods the line has. */
      spans: boolean;
      /** @description Whether each line has one period in every version of the dataset, by its definition, as with a window of the latest year or of one year, a filter to one year, and a growth, rank or aggregate that leaves one row for a line's years. Where spans is true, the periods of two lines can differ, such as the years of their highest values. Where false, a version can hold several periods. */
      one_period: boolean;
      /** @description What the values are, which says what a step may do with them. Every step may filter, join, subtract, or take the mean, the highest or the lowest of any of them. figures: amounts and counts, which a step may also add up, divide, rank, and take a relative change of. A percentage that a publisher states without a denominator reads as figures too, and a build refuses to add it up over years, places, providers or recipients, since each has a whole of its own. Two percentages of one place may be added. shares: parts of a whole, in per cent of it. A step may add up shares of one whole over members within a year, such as each provider's share of the total, and not over years. It may not add up shares of different wholes, such as aid as a share of the GDP of each recipient, which a share step with match keyed gives over each column of its by. rates: one measure per another, such as aid per person, which a step may rank and take a relative change of, and not add up or divide. relative_changes: changes in proportion to the first value, each of a whole of its own, which a step may do the same with. positions: places in a ranking, and position_changes: differences of such places, which a step may not add up, divide, rank or take a relative change of. A step that uses values as they may not be answers 422 derive_step_invalid when it is posted. A value that the client does not know reads as values that no step can add up. Absent where the definition does not say, because its shape names a variable alone or has a denominator, which a rate and a percentage both have, or because it joins values of two kinds. */
      values?:
        | ("figures" | "shares" | "rates" | "relative_changes" | "positions" | "position_changes")
        | (string & {});
      /** @description How many calculations deep the dataset is, 0 for a base dataset and one more than its deepest input for a derived one. A calculation over it is one deeper, and x-input-bounds.derive_depth of this document is the deepest that a derive can be. */
      depth: number;
    };
    /**
     * Format: date-time
     * @description The time the data were built, which says how old they are. On a base version it equals built_at. On a derived version it is the oldest built_at of the base versions under it, through every derived version between, while built_at is when the calculation ran. Absent where that is not known, as when a version under it has no record left or was built again since.
     */
    DataBuiltAt: string;
    /** @description The dataset's latest_version, and one item of the versions list (GET /v2/datasets/{id}/versions). retention and expires_at are as fresh as the short class makes them. */
    VersionRef: {
      id: components["schemas"]["VersionId"];
      /** Format: date-time */
      built_at: string;
      data_built_at?: components["schemas"]["DataBuiltAt"];
      release?: components["schemas"]["ReleaseId"];
      stale?: boolean;
      retention: components["schemas"]["Retention"];
      expires_at?: components["schemas"]["RetentionExpiresAt"];
      href: string;
    } & components["schemas"]["RetentionRuleExtensible"];
    /** @description How long the version is kept. temporary expires at expires_at, kept stays while a component or a hold draws on it, and permanent, which a citation makes, never expires and keeps its dataset's definition. A value the client does not know reads as temporary with no known expiry. */
    Retention: ("temporary" | "kept" | "permanent") | (string & {});
    /**
     * Format: date-time
     * @description When a temporary version expires. Present exactly when retention is temporary.
     */
    RetentionExpiresAt: string;
    RetentionRule: unknown;
    DefinitionBase: {
      /** @constant */
      identity_version: 2;
      family?: string;
      shape:
        | {
            variable: components["schemas"]["DefinitionBase_node"];
          }
        | (
            | {
                measure?: components["schemas"]["DefinitionBase_node"];
                population_type?: components["schemas"]["DefinitionBase_node"];
                stat_type?: components["schemas"]["DefinitionBase_node"];
                measurement_qualifier?: components["schemas"]["DefinitionBase_node"];
                measurement_denominator?:
                  | {
                      ref: components["schemas"]["DefinitionBase_node"];
                    }
                  | {
                      unresolved: true;
                    };
                slots?: {
                  [key: string]:
                    | components["schemas"]["DefinitionBase_binding"]
                    | {
                        absent: true;
                      }
                    | {
                        exact: components["schemas"]["DefinitionBase_node"];
                      };
                };
              }
            | unknown
            | unknown
            | unknown
            | unknown
            | unknown
          );
      roles?: {
        [key: string]: components["schemas"]["DefinitionBase_nodes"];
      };
      open_roles?: components["schemas"]["DefinitionBase_roleName"][];
      /** @description Whether the rows have the group totals, such as DAC countries, of each party in open_roles, left_out by default. A definition that names a variable opens no party, so there it is of each party that roles does not name, kept by default, and stored only as left_out. Dropped where neither holds. */
      party_totals?: ("left_out" | "kept") | (string & {});
      window?: {
        kind: ("all" | "latest" | "range") | (string & {});
        from?: number | null;
        to?: number | null;
        include?: (("partial" | "projected") | (string & {}))[];
      };
      unit?: {
        currency: string | components["schemas"]["DefinitionBase_role"];
        prices: ("current" | "constant") | (string & {});
        base_year?: number;
      };
      facets?: {
        provenance?: components["schemas"]["DefinitionBase_binding"];
        measurement_method?: components["schemas"]["DefinitionBase_binding"];
        unit?:
          | components["schemas"]["DefinitionBase_binding"]
          | {
              national_currency: components["schemas"]["DefinitionBase_role"];
            };
      };
    };
    DefinitionBase_roleName: string;
    DefinitionBase_role: {
      role: ("provider" | "recipient" | "place") | (string & {});
    };
    DefinitionBase_node: string;
    DefinitionBase_nodes: components["schemas"]["DefinitionBase_node"][];
    DefinitionBase_binding:
      | null
      | components["schemas"]["DefinitionBase_node"]
      | {
          set: components["schemas"]["DefinitionBase_nodes"];
        };
    /** DerivedDefinition */
    StoredDerivedV2: {
      /**
       * Identity Version
       * @constant
       */
      identity_version: 2;
      /** Inputs */
      inputs: {
        [key: string]: string | components["schemas"]["StoredDerivedV2_FixedInput"];
      };
      /** Steps */
      steps: (
        | components["schemas"]["StoredDerivedV2_Rank"]
        | components["schemas"]["StoredDerivedV2_Aggregate"]
        | components["schemas"]["StoredDerivedV2_Share"]
        | components["schemas"]["StoredDerivedV2_Growth"]
        | components["schemas"]["StoredDerivedV2_Compare"]
        | components["schemas"]["StoredDerivedV2_Join"]
        | components["schemas"]["StoredDerivedV2_Filter"]
      )[];
    };
    /** Aggregate */
    StoredDerivedV2_Aggregate: {
      /** As */
      as: string;
      /** Input */
      input: string;
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      op: "aggregate";
      /** By */
      by:
        | string
        | components["schemas"]["StoredDerivedV2_Level"]
        | (string | components["schemas"]["StoredDerivedV2_Level"])[];
      /** Operation */
      operation?: ("sum" | "mean" | "max" | "min") | (string & {});
      /**
       * Period
       * @constant
       */
      period?: "all";
      /** Allow Sparse */
      allow_sparse?: boolean;
      /** Leave Out */
      leave_out?: components["schemas"]["StoredDerivedV2_LeftOut"][];
    };
    /** CodeSelection */
    StoredDerivedV2_CodeSelection: {
      /** Column */
      column: string;
      /** In */
      in: string[];
    };
    /** Compare */
    StoredDerivedV2_Compare: {
      /** As */
      as: string;
      /** Input */
      input: string;
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      op: "compare";
      /** Of */
      of: string;
      /** By */
      by?:
        | string
        | string[]
        | {
            [key: string]: string;
          };
      /** Operation */
      operation?: ("difference" | "sum") | (string & {});
    };
    /** Comparison */
    StoredDerivedV2_Comparison: {
      /** Column */
      column: string;
      /** Comparison */
      comparison: (">" | ">=" | "<" | "<=" | "=" | "!=") | (string & {});
      /** Value */
      value: string | number | components["schemas"]["StoredDerivedV2_Latest"];
    };
    /** Filter */
    StoredDerivedV2_Filter: {
      /** As */
      as: string;
      /** Input */
      input: string;
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      op: "filter";
      /** Where */
      where:
        | components["schemas"]["StoredDerivedV2_Comparison"]
        | components["schemas"]["StoredDerivedV2_CodeSelection"]
        | components["schemas"]["StoredDerivedV2_PlaceLevelSelection"];
    };
    /** FixedInput */
    StoredDerivedV2_FixedInput: {
      /** Dataset */
      dataset: string;
      /** Version */
      version: string;
    };
    /** Growth */
    StoredDerivedV2_Growth: {
      /** As */
      as: string;
      /** Input */
      input: string;
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      op: "growth";
      period?: components["schemas"]["StoredDerivedV2_Interval"];
      /** Operation */
      operation?: ("difference" | "relative") | (string & {});
    };
    /** Interval */
    StoredDerivedV2_Interval: {
      /** From */
      from?: "latest" | number | components["schemas"]["StoredDerivedV2_Latest"];
      /** To */
      to?: "latest" | number | components["schemas"]["StoredDerivedV2_Latest"];
    };
    /** Join */
    StoredDerivedV2_Join: {
      /** As */
      as: string;
      /** Input */
      input: string;
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      op: "join";
      /** Of */
      of: string;
      /** By */
      by:
        | string
        | string[]
        | {
            [key: string]: string;
          };
    };
    /** Last */
    StoredDerivedV2_Last: {
      /** Last */
      last: number;
    };
    /** Latest */
    StoredDerivedV2_Latest: {
      /** Latest */
      latest: number;
    };
    /**
     * LeftOut
     * @description The members of a column that a sum leaves out, by name.
     */
    StoredDerivedV2_LeftOut: {
      /** Column */
      column: string;
      /** Values */
      values: string[];
    };
    /** Level */
    StoredDerivedV2_Level: {
      /** Role */
      role: string;
      /** Level */
      level: number;
    };
    /**
     * PlaceLevelSelection
     * @description The rows whose place or party in `column` sits at one level of place, by the types that the
     *     graph gives it when the version is built. An aggregate such as the euro area sits at none. With
     *     `strict`, a place whose level is not known refuses the build. Without it, that place is left
     *     out, and a `members_left_out` warning names it.
     */
    StoredDerivedV2_PlaceLevelSelection: {
      /** Column */
      column: string;
      /** Place Level */
      place_level:
        | (
            | "Country"
            | "Continent"
            | "AdministrativeArea1"
            | "AdministrativeArea2"
            | "City"
            | "EurostatNUTS1"
            | "EurostatNUTS2"
            | "EurostatNUTS3"
          )
        | (string & {});
      /** Strict */
      strict?: boolean;
    };
    /** Rank */
    StoredDerivedV2_Rank: {
      /** As */
      as: string;
      /** Input */
      input: string;
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      op: "rank";
      /**
       * By
       * @constant
       */
      by: "value";
      /** Order */
      order?: ("asc" | "desc") | (string & {});
      /**
       * Limit
       * @description Lines that tie with the last one are kept above it.
       */
      limit?: number | "all";
      /** Period */
      period?:
        | "latest"
        | number
        | components["schemas"]["StoredDerivedV2_Latest"]
        | components["schemas"]["StoredDerivedV2_Last"]
        | components["schemas"]["StoredDerivedV2_Span"]
        | "all";
      /** Operation */
      operation?: ("sum" | "mean" | "max" | "min") | (string & {});
      /** Per Period */
      per_period?: boolean;
      /** Output */
      output?: ("amount" | "position") | (string & {});
      /** Partition By */
      partition_by?: string | string[];
      /** Allow Sparse */
      allow_sparse?: boolean;
    };
    /** Share */
    StoredDerivedV2_Share: {
      /** As */
      as: string;
      /** Input */
      input: string;
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      op: "share";
      /** Of */
      of: string;
      /** By */
      by?:
        | string
        | string[]
        | {
            [key: string]: string;
          };
      /** Operation */
      operation?: ("share" | "quotient") | (string & {});
      /** Match */
      match?: ("keyed" | "pooled") | (string & {});
    };
    /** Span */
    StoredDerivedV2_Span: {
      /** From */
      from: "latest" | number | components["schemas"]["StoredDerivedV2_Latest"];
      /** To */
      to: "latest" | number | components["schemas"]["StoredDerivedV2_Latest"];
    };
    StoredDefinitionV2:
      components["schemas"]["DefinitionBase"] | components["schemas"]["StoredDerivedV2"];
    /** @description One line per selected series, over time. */
    ChartIntentLine: {
      /** @description Dimension name to value. At most one dimension may be an array of up to 8 values; the rest are single strings. */
      select?: {
        [key: string]: string | string[];
      };
      window?: components["schemas"]["ChartIntentWindow"];
      /** @description The scale of the value axis. "log" plots the axis logarithmically and requires every visible series value to be positive. Absent means linear. */
      scale?: ("linear" | "log") | (string & {});
      /** @description Fixed bounds for the value axis. Both keys are required when `range` is present, and a null bound follows the data. The fixed range must contain the visible data. */
      range?: {
        min: number | null;
        max: number | null;
      };
      /** @description Draws the series in value order instead of member-id order. Each series moves whole, so a table's rows keep their period order within a series. `by` is "value" and `direction` is "descending" (largest first) or "ascending". `period` names the period the series are ranked at; omitted, they are ranked at the period where the most drawn series hold a value, the later period on a tie. A series with no value at that period comes last. A table needs one unit across its series to be ordered. A refresh that can no longer rank as asked still draws the series. */
      order?: {
        /** @constant */
        by: "value";
        direction: ("descending" | "ascending") | (string & {});
        period?: string;
      };
    };
    /** @description Bars compare entities or periods, never both. */
    ChartIntentBar: {
      /** @description Dimension name to value. At most one dimension may be an array of up to 30 values; the rest are single strings. */
      select?: {
        [key: string]: string | string[];
      };
      window?: components["schemas"]["ChartIntentWindow"];
      /** @description Bars are measured from zero, which a logarithmic axis does not have. */
      scale?: "linear" | (string & {});
      /** @description Fixed bounds for the value axis. Both keys are required when `range` is present, and a null bound follows the data. The fixed range must contain the visible data. */
      range?: {
        min: number | null;
        max: number | null;
      };
      /** @description Draws the series in value order instead of member-id order. `by` is "value" and `direction` is "descending" (largest first) or "ascending". The bars are ranked at the period they stand at, which the platform chooses, so no `period` is named. */
      order?: {
        /** @constant */
        by: "value";
        direction: ("descending" | "ascending") | (string & {});
      };
    };
    ChartIntentTable: {
      /** @description Dimension name to value. Any dimension may be an array; rows are the cross-product of all values. */
      select?: {
        [key: string]: string | string[];
      };
      window?: components["schemas"]["ChartIntentWindow"];
      /** @description Draws the series in value order instead of member-id order. Each series moves whole, so a table's rows keep their period order within a series. `by` is "value" and `direction` is "descending" (largest first) or "ascending". `period` names the period the series are ranked at; omitted, they are ranked at the period where the most drawn series hold a value, the later period on a tie. A series with no value at that period comes last. A table needs one unit across its series to be ordered. A refresh that can no longer rank as asked still draws the series. */
      order?: {
        /** @constant */
        by: "value";
        direction: ("descending" | "ascending") | (string & {});
        period?: string;
      };
    };
    /** @description One value with its label and unit: the latest observed period within the window. */
    ChartIntentKeyNumber: {
      /** @description Dimension name to value, naming exactly one series. */
      select?: {
        [key: string]: string;
      };
      window?: components["schemas"]["ChartIntentWindow"];
      /** @description A derived comparison between two observed periods of the primary series. `basis` names the two periods in order, from then to. `derivation` selects how the comparison is computed and absent means "difference". */
      change?: {
        /** @description The two periods being compared, in order: [from, to]. Each is a period label or a relative period, e.g. [{"anchor": "latest", "offset": -1}, {"anchor": "latest", "offset": 0}]. */
        basis: (string | components["schemas"]["ChartIntentRelativePeriod"])[];
        /** @description How the change is computed. Absent means "difference". */
        derivation?: ("difference" | "percent_change") | (string & {});
      };
    };
    /** @description Each side is a period label at the frame's grain, e.g. "2024", the frame's span, e.g. "2018/2022", or a relative period, e.g. {"anchor": "latest", "offset": -9}. An omitted side runs to the edge of the frame's coverage; omitting the window entirely means full coverage. */
    ChartIntentWindow: {
      start?: string | components["schemas"]["ChartIntentRelativePeriod"];
      end?: string | components["schemas"]["ChartIntentRelativePeriod"];
    };
    /** @description A period counted from the latest one: `anchor` "latest" is the newest period at least half of the component's series hold, and `offset` moves back from it by whole periods at the frame's grain, 0 for the anchor itself. It is resolved to a period label each time the component is drawn. */
    ChartIntentRelativePeriod: {
      /** @constant */
      anchor: "latest";
      offset: number;
    };
    /** @description The set of an edit. roles and facets merge by key, so a named role or facet axis is replaced whole and every other one stays. window, unit and open_roles are replaced whole. null inside facets is a binding, as in a definition. Removal is clear, beside set. A set shape whose measure differs from the base's refuses 422 edit_changes_shape; its slots may change. slots merges into the base shape's slots by property and keeps the measure, and goes without shape. */
    DefinitionSet: {
      shape?: components["schemas"]["DefinitionBase"]["shape"];
      /** @description Constraint slots to bind, by property id, each to one code, which takes in its descendants. A named slot is replaced whole and every other slot stays. A slot bound to anything but one code answers 400 request_invalid at /set/slots, and so do a base whose shape names a variable and an edit that also sets shape. A code that is no code of the slot's code system answers 422 requested_option_unavailable at /set/slots/<property>, as one in the slots of a definition's shape does at /definition/shape/slots/<property> and one in those of set.shape at /set/shape/slots/<property>, where a code the base already binds on that slot is accepted. Each constraint-slot item of GET /v2/datasets/{id}/options carries the edit that sets its code here. */
      slots?: {
        [key: string]: components["schemas"]["DefinitionBase_node"];
      };
      roles?: components["schemas"]["DefinitionBase"]["roles"];
      open_roles?: components["schemas"]["DefinitionBase"]["open_roles"];
      window?: components["schemas"]["DefinitionBase"]["window"];
      unit?: components["schemas"]["DefinitionBase"]["unit"];
      facets?: components["schemas"]["DefinitionBase"]["facets"];
      party_totals?: components["schemas"]["DefinitionBase"]["party_totals"];
    };
    /** @description An unversioned derive request. The stored definition also carries identity_version. An unknown input, an unmapped ops_ id among them, answers 404 dataset_unknown at its pointer, and a fixed version with no row 404 version_unknown at its version. */
    DefinitionDerived: {
      inputs: {
        [key: string]:
          | components["schemas"]["DatasetOrOldId"]
          | {
              dataset: components["schemas"]["DatasetOrOldId"];
              version: components["schemas"]["VersionId"];
            };
      };
      steps: components["schemas"]["StoredDerivedV2"]["steps"];
    };
    DatasetCreateRequest:
      | {
          definition: components["schemas"]["DefinitionBase"];
        }
      | {
          id: components["schemas"]["SpecId"];
          definition: components["schemas"]["StoredDefinitionV2"];
        }
      | components["schemas"]["Edit"]
      | {
          derive: components["schemas"]["DefinitionDerived"];
        };
    /** @description One option of a dataset (GET /v2/datasets/{id}/options), split by kind. entity is a provider, recipient or place option, facet a source, unit or method option, slot a constraint slot's code, currency a currency the unit conversion converts to and base_year a base year it converts at. A kind the client does not know is an option it shows by id and label alone. */
    OptionItem:
      | components["schemas"]["OptionEntity"]
      | components["schemas"]["OptionFacet"]
      | components["schemas"]["OptionSlot"]
      | components["schemas"]["OptionCurrency"]
      | components["schemas"]["OptionBaseYear"];
    /** @description The first and last years the option has data for. */
    OptionCoverage: {
      from: number;
      to: number;
    };
    OptionEntity: {
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      kind: "entity";
      id: string;
      label: string;
      /** @description On a provider or recipient option that is no single party. total is the published sum of other parties, which counts them twice beside any of them. residual is an amount the publisher gives no single party, such as one it leaves unallocated. A kind the client does not know reads as total. */
      party_kind?: ("total" | "residual") | (string & {});
      coverage?: components["schemas"]["OptionCoverage"];
      rows?: number;
      rows_exact?: boolean;
      edits: components["schemas"]["OptionEdits"];
    };
    /** @description The changes an option offers, each ready to post to POST /v2/datasets. An edit that POST /v2/datasets refuses is left out, such as the one that states the unit the dataset already states. A constraint slot's code with no counted rows offers none, though POST /v2/datasets may still accept its edit. */
    OptionEdits: {
      /** @description The words of the choice, such as Kenya, Add Kenya or Constant 2022 euros. */
      label: string;
      /** @description What the edit does to the axis. set gives the dataset this option alone. add and remove change the members of an entity role by this entity. An entity the role does not bind has add, and one it binds remove. */
      change: ("set" | "add" | "remove") | (string & {});
      /** @description The price basis the edit states, on a currency or base_year option. A currency has at most one edit at each. Where the basis has years_without_rate, the edit also sets the window to its coverage, and it is absent on a dataset of the latest year, which no window of coverage states. */
      prices?: ("current" | "constant") | (string & {});
      edit: components["schemas"]["Edit"];
    }[];
    OptionFacet: {
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      kind: "facet";
      id: string;
      label: string;
      coverage?: components["schemas"]["OptionCoverage"];
      rows?: number;
      rows_exact?: boolean;
      edits: components["schemas"]["OptionEdits"];
    };
    OptionSlot: {
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      kind: "slot";
      id: string;
      label: string;
      rows?: number;
      rows_exact?: boolean;
      /** @description The code's parent node in its hierarchy. */
      parent?: components["schemas"]["NodeId"];
      edits: components["schemas"]["OptionEdits"];
    };
    /** @description The id is the currency's ISO 4217 code and the label its plural noun, such as euros. */
    OptionCurrency: {
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      kind: "currency";
      id: string;
      label: string;
      /** @description The roles whose one bound entity has this currency as its national currency, of provider, recipient and place. Absent when none has. */
      roles?: string[];
      /** @description Its conversion at current prices. Absent when no year converts. */
      current?: components["schemas"]["ConversionPrices"];
      /** @description Its conversion at constant prices, with base_years and base_year. Absent when no year or no base year converts. */
      constant?: components["schemas"]["ConversionPrices"];
      edits: components["schemas"]["OptionEdits"];
    };
    OptionBaseYear: {
      /**
       * @description discriminator enum property added by openapi-typescript
       * @enum {string}
       */
      kind: "base_year";
      id: string;
      label: string;
      edits: components["schemas"]["OptionEdits"];
      /** @description Whether it is the base year of the unit in force, which the dataset's definition states as constant prices in this currency at that base year. A constant-price unit the dataset serves natively, with no unit stated, marks none. */
      active: boolean;
    };
    /** @description One price basis a currency converts the dataset at, on a currency item of the options of a dataset, whose id is the currency's ISO 4217 code and label its plural noun, such as euros. */
    ConversionPrices: {
      /** @description The first and last years a request at this price basis shows. Where a year has no rate, they are the window that converts and holds the most years with rows, and both are years with rows. */
      coverage: {
        from: number;
        to: number;
      };
      /** @description The years in which the dataset has rows and the conversion tables have no exchange rate this price basis reads, as spans of first and last year. A build refuses a year without one, so the option's edit at this price basis then also sets the window to coverage. Absent when every such year has its rates, as at current prices in the currency the rows are in, which reads none. */
      years_without_rate?: {
        from: number;
        to: number;
      }[];
      /** @description At constant prices, every base year a request converts at, as ascending spans of first and last year, so a year between two spans does not convert. axis=base_year with this currency lists the same years, each with its edit. */
      base_years?: {
        from: number;
        to: number;
      }[];
      /** @description At constant prices, the base year a question that names none takes, and the one the option's edit states. It is the default base year where that converts, else the latest year before it that has both an exchange rate and a deflator, else the first after it. */
      base_year?: number;
      /** @description Whether this currency at this price basis is the unit in force, as the active unit option of POST /v2/search/resolve states it. The currency and price basis are the ones the definition's unit states, a role's national currency read as the code the conversion gives that role, and where the definition states none, the unit facet's currency and the price basis the dataset serves. At most one price basis of one currency item is active. At constant prices axis=base_year with this currency marks the stated base year active, which can differ from base_year. */
      active: boolean;
    };
    /** @description A version's facts, the response of a version request and of GET /v2/datasets/{id}/versions/{cv}. A rebuild request whose build returns another cv_ adds requested, rows_changed and changed on a version request and on the job's result. */
    VersionFacts: {
      files?: components["schemas"]["Files"];
      retention: components["schemas"]["Retention"];
      expires_at?: components["schemas"]["RetentionExpiresAt"];
      /** @description On a rebuild that returns another cv_, the id the request named. */
      requested?: components["schemas"]["VersionId"];
      /** @description On a rebuild that returns another cv_. true when the canonical rows differ, false when they match, and absent when the old digest is unknown. It does not say which figure moved, and an upstream identifier rename alone can make it true. */
      rows_changed?: boolean;
      /** @description On a rebuild that returns another cv_. Names what moved, such as source_revision or build_rule. Absent when the rows differ and the stored versions record no cause. A name the client does not know still means that thing moved, and the client shows it as written. */
      changed?: string[];
    } & (WithRequired<
      components["schemas"]["VersionFactsBaseExtensible"],
      "rows_sha256" | "cite_as"
    > &
      components["schemas"]["RetentionRuleExtensible"]);
    /** @description What a version states of its rows and of how they were made, on a version request, on GET /v2/datasets/{id}/versions/{cv} and in a tool's answer. */
    VersionFactsBase: {
      id: components["schemas"]["VersionId"];
      dataset: components["schemas"]["DatasetRef"];
      /**
       * Format: uri
       * @description The link to cite the version by, /v/{cv} on the public site the service is configured with, such as https://developmentfinance.org/v/cv_... in production. CITATION.cff, README and datapackage.json in the bundle print it.
       */
      cite_as?: string;
      /** @description The citation of the version in one line, such as OECD DAC2A (2026), via the Development Finance Observatory. Its year is that of the data. It does not have the texts that publishers ask for, which citation states as attribution. Absent where the version states no citation. */
      cite_text?: string;
      /** Format: date-time */
      built_at: string;
      data_built_at?: components["schemas"]["DataBuiltAt"];
      release?: components["schemas"]["ReleaseId"];
      /** @description A short name for the version, for a heading, a list or a file. It names the measure and the parties, and two versions can have the same one. Use sentence to tell versions apart. Of a derived version, what its last step does and to what, such as Ranked recipients by gross ODA, keeping the top 10. Absent where the build could not write it, and on a version built before versions had a title, whose sentence is its short name. */
      title?: string;
      /** @description What the version holds, complete enough that two datasets with different rows read differently. Of a base version, its title, the years, the unit, the sources, what of a provider's aid the figures count, and what the title leaves out, such as the members of a long list. Of a derived version, its last step with every choice it makes, the years, the unit, the steps before it and the sentence of each dataset it reads. The build writes it once, and every read of the version gives the same. Absent where the build could not write it. */
      sentence?: string;
      /** @description The SHA-256 of the canonical row bytes alone. It says whether the rows changed across versions and across a rebuild. Two derived versions with identical rows and different inputs have different ids and the same rows_sha256. */
      rows_sha256?: string;
      coverage: components["schemas"]["Coverage"];
      /** @description One entry per line of the rows, in frame order, at most limits.series_page a body. Later ones are paged by next_page_token. An estimate continuation of a line, rows a source states as estimated beside the reported rows they continue, folds into the entry of the line it continues, in a base version and in a derived version whose inputs' base versions recorded the continuation, so series_total and coverage.series count the folded entry once. */
      series: components["schemas"]["Series"][];
      series_total: number;
      /** @description The one unit that every row is in, the same value as description.about.unit of a component that draws them all. ref is the id that the rows carry. Null where the rows are in several units, or where the data declares none. Absent from a version whose build did not state it, which says nothing of its units. */
      unit?: components["schemas"]["DescriptionUnit"];
      /** @description The unit of part_value and whole_value, the two amounts that each row of a share was divided from. Present only on a derived version whose rows are those of a share among its own steps. The last step is the share, or a filter, or a rank that gives values of one period each, with only such filters and ranks between. Its preview and its files then have the two amounts as columns. Absent after any other step, after a rank by a value over several periods or one that gives positions, and where the share is a dataset that the version reads as an input. Null where the data declares no unit for them, or the two sides name theirs in other words. */
      amounts_unit?: components["schemas"]["DescriptionUnit"];
      /** @description Present when the version has more series than the body lists. GET /v2/datasets/{id}/versions/{cv} with this page_token lists the next ones. */
      next_page_token?: string;
      /** @description The first rows of the version, as a reader sees them. */
      preview?: components["schemas"]["PreviewRow"][];
      /** @description The sources to cite. Of a derived version, those of every base version under it, each once, as the one built last read it. Absent where a version under it states none. */
      citation?: components["schemas"]["Citation"][];
      files: Record<string, never>;
      /** @description Names the dataset's dimensions, such as recipient and sector, and describes the columns for building components. Of a derived version, the columns of its rows other than the period and the variable, as format=frame names them (stat_var_crsPurpose where the other formats have crsPurpose), without a count, and absent where the version has no rows. */
      dimensions?: {
        name: string;
        /** @description The number of members the version holds on the dimension. Absent on a derived version, which does not record it. */
        count?: number;
        /** @description The side of the flow the dimension counts members on, origin or destination. Absent for a dimension on no flow side, such as years. */
        axis?: ("origin" | "destination") | (string & {});
        /** @description The words a sentence names the dimension's members with, such as singular and plural. */
        noun?: {
          singular: string;
          plural: string;
        };
      }[];
      /** @description How a base version was built, rendered at read from the version's recorded manifest. */
      trace?: {
        release: components["schemas"]["ReleaseId"];
        /** @description The sources the build read. */
        sources: {
          source: components["schemas"]["NodeId"];
          /** @description The source revision the build read. */
          revision: string;
          /** @description How the build knew the revision. */
          known_by: string;
        }[];
        /** @description The end of the window the build read, and what set it. */
        window_end?: {
          /** @description The window as the build recorded it, such as {kind all, origin default, start_year 2015, end_year 2016}. A window whose end the clock set states its years alone, without kind and origin. end_year is null when the window is open and starts after the year the build ran in, so the build read every later year its sources have. */
          window: {
            kind?: string;
            origin?: string;
            start_year: number;
            end_year: number | null;
          };
          origin: string;
        };
        /** @description The facet values the build bound. */
        facets: Record<string, never>[];
        /** @description The unit conversions the build applied. */
        conversions?: Record<string, never>[];
      };
      /** @description The cautions of this version. A calculation states those of its own build first, then each caution of its inputs that holds for the rows it reads, once, with the names of those inputs in the warning's inputs. */
      warnings?: components["schemas"]["Warning"][];
      next?: components["schemas"]["NextRequest"][];
      /** @description Of a derived version, the cv_ of each input it read, by input name, rendered at read from the version's recorded inputs. */
      inputs?: {
        [key: string]: components["schemas"]["VersionId"];
      };
      /** @description Of a version of a definition with party_totals left_out, the entries it left out. Of a derived version, the group totals its inputs were read without, empty where there were none. */
      party_totals_left_out?: components["schemas"]["LabelledNode"][];
      /** @description Of a derived version with a growth over a sum, the members that the sum adds in one of the two years compared and has no figure for in the other. One entry for each growth and each place or party the sum adds up. Two entries of one growth count the same rows, so their amounts do not add. Empty where every member has both years. Null where the members are not known, because the rows behind the sum do not tell them apart or cannot be read again. The sum can be a step, or a stored calculation that the growth reads. Absent where the version has no growth over a sum. Where they alter a change enough to misread it, a one_year_members warning says so in words. */
      one_year_members?: components["schemas"]["OneYearMembers"][] | null;
      /** @description What relative periods resolved to. A derived dataset resolves them once for its whole tree by the rule half1, the newest period that at least half of the series of every input that a step with a relative period reads, directly or through the steps under it, hold, and every relative period of the tree counts from it. Two inputs that a step matches by columns are counted as pairs, each with the periods that both sides hold, so the period is one that at least half of the pairs have on both sides, also where one of the two inputs alone is read through a relative period and the other keeps its years. Where a definition or a filter lists 2 to 16 places or parties, the reader names them, and the rule is named1, the newest such period that every one of them has, where it is no more than 5 years older than the one half1 gives. Where half1 gives no period, or one more than 5 years older than the newest any of the named has, it is the newest that all of them with a value in those 5 years have, and the others are left out. A year without a row that counts as zero, in which another series of the input has a row, is one they have, and the rows of that year then state the zero. A longer list, or a role left open, is a group, for which half1 stands. Where no period meets the pairs or the names, the period is the one the rule gives without them, and left_out has the series that lack it. A rebuild resolves them the same way. A version whose tree has no relative period but a growth start the build chose states from alone. */
      resolved_periods?:
        | {
            /** @description The latest period the relative periods count from. */
            period?: string;
            /** @description The rule that chose the period, for a derived dataset half1 or, where every named place or party with a recent value has the period and half1 alone would give another or none, named1. */
            rule?: string;
            /** @description The series that hold no value at the period. A version that is no calculation names a variable without any value there once, and then up to 100 other series, those with the newest last_year first. coverage.held_back counts them all. Absent where the version does not count its series. */
            left_out?: {
              /** @description The input name, in a derived version. Absent where the series is a pair that two inputs were counted in, and where two inputs read its dataset. */
              input?: string;
              label: string;
              /** @description The newest year before the period in which the series has a value. Absent in a derived version, and on a variable without any value at the period. */
              last_year?: number;
            }[];
            /** @description The later period that half1 alone gives, or the newest any of the named has where half1 gives none or one more than 5 years older, where the period is an older one because some of the named places or parties have no value in it. A warning date_coverage_partial names them. */
            newer?: {
              period: string;
              /** @description The ids of each named place or party without a value in that later period, or of each combination of them. */
              without: string[][];
            };
            /** @description The start each growth that states no from started at, by step name, the oldest period at least half the lines of its input hold. A rebuild starts each such growth there. */
            from?: {
              [key: string]: string;
            };
          }
        | unknown
        | unknown;
    };
    /** @description For one growth over a sum and one role, the members with a figure in one of its two years alone. */
    OneYearMembers: {
      /** @description The step whose totals the growth compares, or the input where that is a stored sum itself. */
      step: string;
      /** @description The names of the inputs whose rows the totals add up. The version's inputs give the cv_ of each. */
      inputs: string[];
      /** @description The earlier year compared. */
      window_start: string;
      /** @description The later year compared. */
      window_end: string;
      /** @description Whether window_end is the newest year the sources of the inputs report for the variables read, whatever years were asked for. Where it is, a figure missing for that year may be one not yet published. A year reported in part counts and a projected one does not. False too where the newest year is not known. It is read from the current release each time the version is served, so it can change while the version stays. */
      end_is_latest: boolean;
      /** @description The column whose members these are, such as financingProvider. */
      role: string;
      /** @description How many changes of the version's rows the growth compares, with such a member or without. Those with one are groups and groups_omitted. */
      groups_compared: number;
      /** @description The unit of every amount, as the rows carry it. */
      unit: string | Record<string, never> | null;
      /** @description The changes with such a member, first those whose one-year amounts are the largest share of the change. */
      groups: components["schemas"]["OneYearGroup"][];
      /** @description How many more changes have such a member. */
      groups_omitted: number;
    };
    /** @description One change, with the members behind it that have a figure in one of its two years alone. */
    OneYearGroup: {
      /** @description The members whose change it is, by column. Empty for the one change of a total. */
      key: {
        [key: string]: string;
      };
      /** @description The total of window_start. */
      value_start: number;
      /** @description The total of window_end. */
      value_end: number;
      start_only: components["schemas"]["OneYearFigures"];
      end_only: components["schemas"]["OneYearFigures"];
    };
    /** @description The members with a figure in this year and none in the other. */
    OneYearFigures: {
      count: number;
      /** @description The sum of the figures of every member counted. */
      amount: number;
      /** @description The members of the largest amounts, whatever their sign, largest first. */
      largest: {
        member: string;
        amount: number;
      }[];
    };
    Series: {
      label: string;
      unit?: string;
      first: components["schemas"]["SeriesPoint"];
      latest: components["schemas"]["SeriesPoint"];
      lowest: components["schemas"]["SeriesPoint"];
      highest: components["schemas"]["SeriesPoint"];
      change?: number | null;
      change_value?: number | null;
    };
    SeriesPoint: {
      period: string;
      value: number;
    };
    /** @description One source the version reads, as a citation names it. */
    Citation: {
      source: string;
      /** @description The source's id. GET /v2/graph/node/detail reads its documentation. Absent from a version built before versions recorded it. */
      ref?: components["schemas"]["NodeId"];
      /** @description How the source is cited, such as dataset or publisher. */
      level?: string;
      /** @description The organisation that publishes the source. Absent where the source names none. */
      publisher?: string;
      /** @description The text the publisher asks to be cited by, as it stood when the version was built. Cite the source with it. Absent where the publisher states none. */
      attribution?: string;
      licence?: string;
      /**
       * Format: uri
       * @description The page with the terms of the licence.
       */
      licence_url?: string;
      /**
       * Format: uri
       * @description The publisher's page.
       */
      url?: string;
    };
    /** @description The version's files by format. parquet, csv and xlsx have the same rows, columns and names, read when the version is built, or when a repair or a later build writes its files again. frame is the canonical frame, for checking the version id, with `dcid:` before each stat_var and no names. An entry the version has not written yet is pending. */
    Files: {
      csv?: components["schemas"]["FileDigest"];
      parquet?: components["schemas"]["FileDigest"];
      frame?: components["schemas"]["FileDigest"];
      xlsx?: components["schemas"]["FileLink"];
      bundle?: components["schemas"]["FileLink"];
    };
    FileDigest: {
      href: string;
      bytes?: number;
      sha256?: string;
      state: components["schemas"]["FileState"];
      ready_in?: components["schemas"]["FileReadyIn"];
    };
    FileLink: {
      href: string;
      state: components["schemas"]["FileState"];
      ready_in?: components["schemas"]["FileReadyIn"];
    };
    /** @description Every entry of files has a state. A file not yet written shows as 503 service_unavailable with cause file_pending on the rows URL. A state the client does not know reads as pending. */
    FileState: ("stored" | "pending") | (string & {});
    /** @description Seconds until a pending file is stored. Present only when state is pending. */
    FileReadyIn: number;
    /** @description Split by status. Every job has done. A client treats done true as final and reads result or problem; a job with done false is read again. A succeeded job has result, a failed one has problem, and a queued or running job has neither. cancelled is reserved for a build no caller waits on any more, and a status the client does not know is read by done. A DELETE of a job detaches the caller, and cancels the build only when no other request joined it. */
    Job:
      | components["schemas"]["JobQueued"]
      | components["schemas"]["JobRunning"]
      | components["schemas"]["JobSucceeded"]
      | components["schemas"]["JobFailed"]
      | components["schemas"]["JobOther"];
    JobQueued: {
      id: components["schemas"]["JobId"];
      /** @description What the job does. build is the one kind. */
      kind: string;
      dataset: components["schemas"]["DatasetRef"];
      progress: {
        rows_written: number;
        rows_estimated: number | null;
      };
      /** Format: date-time */
      created_at: string;
      /** @constant */
      status: "queued";
      /** @constant */
      done: false;
    };
    JobRunning: {
      id: components["schemas"]["JobId"];
      /** @description What the job does. build is the one kind. */
      kind: string;
      dataset: components["schemas"]["DatasetRef"];
      progress: {
        rows_written: number;
        rows_estimated: number | null;
      };
      /** Format: date-time */
      created_at: string;
      /** @constant */
      status: "running";
      /** @constant */
      done: false;
    };
    JobSucceeded: {
      id: components["schemas"]["JobId"];
      /** @description What the job does. build is the one kind. */
      kind: string;
      dataset: components["schemas"]["DatasetRef"];
      progress: {
        rows_written: number;
        rows_estimated: number | null;
      };
      /** Format: date-time */
      created_at: string;
      result: components["schemas"]["JobResult"];
      /** @constant */
      status: "succeeded";
      /** @constant */
      done: true;
    };
    JobFailed: {
      id: components["schemas"]["JobId"];
      /** @description What the job does. build is the one kind. */
      kind: string;
      dataset: components["schemas"]["DatasetRef"];
      progress: {
        rows_written: number;
        rows_estimated: number | null;
      };
      /** Format: date-time */
      created_at: string;
      problem: components["schemas"]["Problem"];
      /** @constant */
      status: "failed";
      /** @constant */
      done: true;
    };
    /** @description A job in a status outside the four above, cancelled among them. done says whether it is final, and a final one has result or problem. */
    JobOther: {
      id: components["schemas"]["JobId"];
      /** @description What the job does. build is the one kind. */
      kind: string;
      dataset: components["schemas"]["DatasetRef"];
      progress: {
        rows_written: number;
        rows_estimated: number | null;
      };
      /** Format: date-time */
      created_at: string;
      result?: components["schemas"]["JobResult"];
      problem?: components["schemas"]["Problem"];
      status: string;
      done: boolean;
    };
    /** @description The exact version the job built. Every continuation reads it (follow href), and nothing sends the version request again. A job that ends a rebuild returning another cv_ has requested, rows_changed and changed as the version request does. files is empty once the version is withdrawn, and href then answers why. */
    JobResult: {
      /** @constant */
      kind: "version";
      version: components["schemas"]["VersionId"];
      href: string;
      files: components["schemas"]["Files"];
      requested?: components["schemas"]["VersionId"];
      rows_changed?: boolean;
      /** @description Names what moved, as the version request's changed does. A name the client does not know still means that thing moved, and the client shows it as written. */
      changed?: string[];
    };
    /** @description The body of the version request. A plain version request sends {}. */
    VersionRequest: {
      /** @description Rebuild this version. The window end and relative periods resolve as the version recorded them, so unchanged upstream data return the same cv_. Without rebuild they resolve at build time. A version whose row is gone answers 404 version_unknown. The next of 410 version_expired is this request, {method POST, href /v2/datasets/{id}/versions, body {rebuild cv_...}}. A rebuilt version never becomes the dataset's newest by being built, and the rebuild leaves checked_at and the stale mark as they are. A rebuild of an expired version that returns the same cv_ rewrites its facts and files together, and built_at is the rebuild's time. A rebuild that returns another cv_ answers with requested, rows_changed and changed beside the new version's facts. */
      rebuild?: components["schemas"]["VersionId"];
      /**
       * @description Queue the build as a job and answer 202 at once. Needs a signed-in or first-party caller. An anonymous caller gets 401 unauthenticated.
       * @constant
       */
      priority?: "background";
    };
    /** @description What the node is. A kind the client does not know reads as other. */
    NodeKind:
      | (
          | "place"
          | "group"
          | "organisation"
          | "indicator"
          | "source"
          | "code"
          | "class"
          | "property"
          | "other"
        )
      | (string & {});
    NodeBrowseKind:
      | (
          | "place"
          | "group"
          | "organisation"
          | "indicator"
          | "source"
          | "code"
          | "class"
          | "property"
        )
      | (string & {});
    /** @description What kind of place the node is, on every node of kind place and no other. other is any other place, such as a state of a country, the world or an income group. A type the client does not know reads as other. */
    PlaceType:
      ("country" | "continent" | "subregion" | "continental_union" | "other") | (string & {});
    /** @description The Data Commons that serves the node. A publisher served by several names the first of them, dfo before base, and each of its datasets and provenances names its own. */
    NodeOrigin: ("base" | "dfo" | "un_system") | (string & {});
    /** @description A dataset of a publisher, as its catalogue entry lists it. One with no Dataset node has its provenance's id and label. */
    PublisherDataset: {
      ref: components["schemas"]["NodeId"];
      label: string;
      origin: components["schemas"]["NodeOrigin"];
      provenances: {
        ref: components["schemas"]["NodeId"];
        label: string;
        origin: components["schemas"]["NodeOrigin"];
      }[];
      description?: string | null;
      licence_type?: string | null;
      /**
       * @deprecated
       * @description The same value as licence_type.
       */
      license_type?: string | null;
      update_cadence?: string | null;
      years_covered?: string | null;
      source_url?: string | null;
    };
    Node: {
      id: components["schemas"]["NodeId"];
      kind: components["schemas"]["NodeKind"];
      place_type?: components["schemas"]["PlaceType"];
      label: string;
      origin: components["schemas"]["NodeOrigin"];
      /** @description The prose held on the node. Omitted when absent. */
      description?: string;
    };
    NodeDetail: {
      id: components["schemas"]["NodeId"];
      kind: components["schemas"]["NodeKind"];
      place_type?: components["schemas"]["PlaceType"];
      label: string;
      origin: components["schemas"]["NodeOrigin"];
      /** @description The prose held on the node. Omitted when absent. */
      description?: string;
      /** @description The catalogue entry for a publisher or the documentation for a Dataset or Provenance. */
      documentation?:
        | {
            source: Record<string, never>;
            data_commons: Record<string, never>;
            datasets: components["schemas"]["PublisherDataset"][];
            exclusions: Record<string, never>[];
          }
        | {
            details: Record<string, never>;
            licence: Record<string, never>;
            scope_and_units: Record<string, never>;
            methodology: Record<string, never>;
            data_notes: string[];
            usage: Record<string, never>;
            transformation_log: Record<string, never>[];
            version_history: Record<string, never>[];
            gaps: string[];
            document_errors: Record<string, never>[];
          };
      coverage?:
        | null
        | {
            place: components["schemas"]["NodeId"];
            years: number[];
            complete: boolean;
          }
        | {
            /** @constant */
            scope: "dfo";
            summary: Record<string, never>;
            default: Record<string, never> | null;
            sources: Record<string, never>[];
            more_sources: number;
          };
      neighbours?: {
        generation: string | null;
        centre: Record<string, never>;
        nodes: Record<string, never>[];
        capped: Record<string, never>[];
      };
    };
    NodeBatch: {
      /** @constant */
      mode: "batch";
      /** @description In request order, with an explicit result for every id. */
      items: (
        | components["schemas"]["Node"]
        | {
            id: components["schemas"]["NodeId"];
            /** @constant */
            status: "not_held";
          }
      )[];
    };
    NameLookup: {
      /** @constant */
      mode: "lookup";
      items: (
        | {
            name: string;
            /** @constant */
            status: "found";
            node: components["schemas"]["Node"];
          }
        | {
            name: string;
            /** @constant */
            status: "ambiguous";
            choices: components["schemas"]["Node"][];
          }
        | {
            name: string;
            /** @constant */
            status: "not_held";
            node?: components["schemas"]["Node"];
            /** @description Nodes with a similar name. Omitted when there is none. */
            near_matches?: components["schemas"]["Node"][];
          }
      )[];
    };
    NodePage: {
      /** @constant */
      mode: "browse";
      kind: components["schemas"]["NodeBrowseKind"];
      items: {
        id: components["schemas"]["NodeId"];
        kind: components["schemas"]["NodeKind"];
        place_type?: components["schemas"]["PlaceType"];
        label: string;
        origin: components["schemas"]["NodeOrigin"];
        /** @description The number of entries under a browse root. */
        count?: number;
        /** @description The source catalogue entry for a source root, including its dataset cards. */
        catalogue?: {
          source: Record<string, never>;
          data_commons: Record<string, never>;
          datasets: components["schemas"]["PublisherDataset"][];
          exclusions: Record<string, never>[];
        };
      }[];
      next_page_token?: string;
    };
    ComponentKind:
      | ("line" | "bar" | "key_number" | "table" | "note" | "source" | "page" | "citation")
      | (string & {});
    /** @description How a line or bar component is shown, as lines, as bars or as a table. */
    ComponentView: ("line" | "bar" | "table") | (string & {});
    /** @description Where a card of a page stands after the card before it. new_line starts a new line of cards, beside stands to the right of the card before it and of any stacked with it, and below stands under the card before it, in the same stack. */
    ComponentLayoutPlace: ("new_line" | "beside" | "below") | (string & {});
    /** @description The place and size of one card of a page as a request gives them. Lengths are in cells, the squares of the Studio board, 20 CSS pixels a side where the root font size is 16 pixels. A member that does not apply to the card's kind or view is stored and has no effect. ComponentLayoutCard says how the members set the card's height. */
    ComponentLayoutCardRequest: {
      place: components["schemas"]["ComponentLayoutPlace"];
      /** @description The card's width in cells. */
      width: number;
      /** @description The height in cells the card had when its author laid the page out, spare_height included. Leave it out to let the content set the height. */
      height?: number;
      /** @description The width of a line chart's or vertical bar chart's plot over its height. */
      plot_ratio?: number;
      /** @description The cells of height each category takes in a chart of horizontal bars. */
      bar_pitch?: number;
      /** @description The body rows a table shows before the reader asks for more. A table with fewer rows shows them all. */
      rows_shown?: number;
      /** @description The empty cells the card is held over the height its content needs. 0 without it. */
      spare_height?: number;
    };
    /** @description The place and size of one card of a page as a response gives them, in the cells of ComponentLayoutCardRequest. The content sets a card's height: plot_ratio, or bar_pitch for horizontal bars, sets a chart's plot, rows_shown sets a table's rows, and the card takes the height these need with its title, text and source, plus spare_height. Where height disagrees, they win. A card grows when its content needs more room, and its text is never clipped. */
    ComponentLayoutCard: {
      /** @description Where the card stands after the card before it. A place the client does not know starts a new line. */
      place: components["schemas"]["ComponentLayoutPlace"];
      /** @description The card's width in cells. */
      width: number;
      /** @description The height in cells the card had when its author laid the page out, spare_height included. It holds the card's place until the card is drawn and its content is measured. After that it counts only on a chart or table with a spare_height above 0, which stands at least this tall. Absent when the author gave none. */
      height?: number;
      /** @description The width of a line chart's or vertical bar chart's plot over its height. The client's own default without it. */
      plot_ratio?: number;
      /** @description The cells of height each category takes in a chart of horizontal bars. The client's own default without it. A category whose name needs more takes more. */
      bar_pitch?: number;
      /** @description The body rows a table shows before the reader asks for more. The client's own default without it. */
      rows_shown?: number;
      /** @description The empty cells the card is held over the height its content needs. 0 without it. */
      spare_height?: number;
    };
    /** @description The source of a component as a request names it, by dataset id. */
    ComponentSourceRequest: {
      dataset: components["schemas"]["DatasetOrOldId"];
      version?: components["schemas"]["VersionId"];
    };
    /** @description The source of a component as a response names it. */
    ComponentSource: {
      dataset: components["schemas"]["DatasetRef"];
      version?: components["schemas"]["VersionId"];
    };
    /** @description Choose a simple series and row limit or a complete catalogue intent. Sending intent on a patch replaces the prior selection. A key number shows one series. One whose selection has several answers 422 binding_invalid, on a create, a revise, a fix and a read, and a live one keeps the last version that had one series. */
    ComponentSelect: {
      series?: string;
      limit?: number;
      /** @description What the component draws and how, in the schema of its kind: ChartIntentLine, ChartIntentBar, ChartIntentTable or ChartIntentKeyNumber. One that does not fit it answers 422 binding_invalid, or select_limit_exceeded where it names too much. select binds a column of the version, by the names in its dimensions, or stat_var, to the values to draw. Without it, or without a stat_var in it, the only variable of the version is drawn. The component supplies type, title and frame_ref. */
      intent?:
        | components["schemas"]["ChartIntentLine"]
        | components["schemas"]["ChartIntentBar"]
        | components["schemas"]["ChartIntentTable"]
        | components["schemas"]["ChartIntentKeyNumber"]
        | Record<string, never>;
    };
    /** @description The members of a component that a read and the answer to a write both state. */
    ComponentBase: {
      id: components["schemas"]["ComponentId"];
      /** @description The component's kind. A kind the client does not know is a component it shows by its links.image, or by id alone. */
      kind: components["schemas"]["ComponentKind"];
      /** @description How a line or bar component is shown. Absent when none is stored, and the component is then shown as its kind. A view the client does not know is shown as the kind too. The selection, the rows, the CSV and the drawing are those of the kind whatever the view, and so is the image, which draws the chart by its kind. A client that shows a chart as a table lays out the table itself. */
      view?: components["schemas"]["ComponentView"];
      revision: number;
      /** @description The title as stored. A create or patch takes 1 to 120 characters. A component mapped from a v1 card or share keeps that card's or share's title whole, which can be longer. */
      title?: string;
      /** @description The text as stored. A create or patch takes at most 1000 characters. A component mapped from a v1 card keeps that card's text whole, which can be longer. */
      text?: string;
      source?: components["schemas"]["ComponentSource"];
      select?: components["schemas"]["ComponentSelect"];
      /** @description How the author of a page laid out its cards, one entry per item, in item order. Absent when the revision has none, and on every other kind. The first card starts a line whatever its place. A line wider than the reader's screen wraps, and a narrow screen shows one column in item order. A withdrawn or unpublished item keeps its entry, so the cards around it keep their places and sizes. A client may ignore the layout and show the items in one column. */
      layout?: components["schemas"]["ComponentLayoutCard"][];
      /** @description On every page and on no other kind. true when an item recorded in this revision of the page has no fixed revision, so the page can show a change made after its own revision. An item that is a page at a fixed revision also counts when an item recorded in that revision has none, at any depth. Notes count, and so do withdrawn and unpublished items. false when every item has a fixed revision, and on an empty page. The value of a revision never changes. A fix with require_snapshot true succeeds only when the page it saves reads false. */
      live?: boolean;
      /** @description The short code of a page's address on the website, /s/{share_code} and /embed/{share_code}. It never changes. A page made from a v1 share has the id of that share. Absent on every other kind, on a page stored before pages had codes, while a change to the v1 share has not reached the page made from it, and where that share shows a note, title or view set on a card, a text card, a card stored by its values, or a theme, none of which a page holds. The address of a page without it has the id of the page. */
      share_code?: string;
      revisions: {
        revision: number;
        /** Format: date-time */
        created_at: string;
        version?: components["schemas"]["VersionId"];
      }[];
      published: boolean;
      listed: boolean;
      /** Format: date-time */
      created_at: string;
    };
    /** @description The version the component draws, which is not part of a revision. A live component keeps the version it draws on until its dataset's latest_version moves. A component that fails the pass keeps its version and reports the reason in fallback. */
    ComponentDrawnOn: {
      version: components["schemas"]["VersionId"];
      /**
       * Format: date-time
       * @description When the component started drawing that version.
       */
      since?: string;
      /** @description Present while the component keeps a version because the pass could not move it. The reason is one value of a closed set, one per failed check. Null or absent when the component drew its latest version. */
      fallback?: null | {
        wanted: components["schemas"]["VersionId"];
        /** @description labels_unreadable means the labels of the wanted version's rows could not be read, so the component keeps its old drawing, and the pass tries it again only after those rows change. */
        reason:
          | ("value_unmatched" | "limit_exceeded" | "version_incompatible" | "labels_unreadable")
          | (string & {});
      };
    };
    /** @description The component as a write stored it, which every write answers. GET of the component adds payload, warnings, description, links, cite_as and history. */
    ComponentStored: {
      /** @description The items of a page, as component ids. */
      items?: components["schemas"]["ComponentId"][];
      drawn_on?: components["schemas"]["ComponentDrawnOn"];
      /**
       * @description Present only in the answer to a DELETE. A read of a withdrawn component answers 410 component_withdrawn.
       * @constant
       */
      withdrawn?: true;
    } & components["schemas"]["ComponentBaseExtensible"];
    /** @description A revision is the component's editing state, kind, view, title, text, source, select, items, layout and published. A revision never changes. The JSON response includes drawn_on and payload only for a current drawing. */
    Component: {
      /** @description The items of a page, as component ids, or with expand=items as the components drawn in place. */
      items?: (components["schemas"]["ComponentId"] | components["schemas"]["Component"])[];
      /** @description Why each item of a page read with expand=items stays an id, in item order. Absent when every item is shown. */
      problems?: components["schemas"]["ItemProblem"][];
      drawn_on?: {
        retention?: components["schemas"]["Retention"];
        expires_at?: components["schemas"]["RetentionExpiresAt"];
        /** @description Whether the drawing may not be the latest. True when the drawn version is not the latest_version of the dataset the component follows, or when that dataset is stale, as GET /v2/datasets/{id} states it in latest_version.stale. A drawn version recorded under an older id of the same data as latest_version counts as that version. Stated by GET of one component, on the component and on each of the live items of a page read with expand=items. Absent on a component whose source names a version, on a fixed item of a page, on a note and on a page itself, while the dataset has no latest_version or its freshness could not be read in time, and in listings. */
        stale?: boolean;
        /** @description Why the last build of the dataset's next version was refused, present only beside stale true. A step of the calculation surely counts the same amounts twice (series_counted_twice, stock_added_over_years), divides by a total that does not include the part (share_part_outside), puts amounts in different units, or in a unit the data does not state, into one figure (unlike_units), or adds up percentages or other ratios of several years, or of different wholes such as several places (ratio_added_over_years). The value is for the first cause of that refusal where it has several. The drawing keeps its version until a build succeeds. The member is present while the refusal stands, and a version request for the dataset (POST /v2/datasets/{id}/versions) then answers the refusal whole. It is absent once a new build is due, for example after the data the calculation reads has changed, and stale alone then says that the drawing may not be the latest. A client reads a value it does not know as stale alone. */
        stale_reason?:
          | (
              | "series_counted_twice"
              | "stock_added_over_years"
              | "share_part_outside"
              | "unlike_units"
              | "ratio_added_over_years"
            )
          | (string & {});
      } & components["schemas"]["ComponentDrawnOnExtensible"];
      /** @description What a live component drew, newest first, one entry for the first drawing and one per switch, and on a fixed item of a page read with expand=items the versions served alongside its saved drawing. The last 50. A version in the history may have expired, and then answers 410 version_expired with its rebuild. */
      history?: {
        version: components["schemas"]["VersionId"];
        /** Format: date-time */
        since: string;
        /** @description The revision current at the switch. */
        revision: number;
        /**
         * @description Present exactly when the entry's version was withdrawn or replaced, and absent otherwise, on the history of any component, live or a fixed item of a page. The entry keeps its place in the history, and a read of the version answers 410, whose code, version_withdrawn or version_replaced, tells which. An expired version, which answers 410 version_expired and a rebuild brings back, is not marked.
         * @constant
         */
        withdrawn?: true;
      }[];
      /** @description The warnings of the version the component draws, as the version states them, then not_kept on a component made by a guest or without a token that shows data nothing keeps, whose params give the version and its expires_at, the day its detail names, where it has one. A published component keeps the version it draws, whoever made it. One made by a guest or without a token does not while it is unpublished, or where a daily limit on new kept versions was spent when it was last stored. A spent limit never lets go of a version the component already keeps and still draws. A revision that leaves it published tries again, and so does each change of version of a live one. A live component has those of the version it draws now. Codes about how DFO prepared the version, and not about its figures, are on the version alone: origin_catalogue_stale, processing_level_undeclared and revision_unavailable. Absent where there is none. */
      warnings?: components["schemas"]["Warning"][];
      payload?: {
        /** @description The rows the component draws, in display order. With an intent, they are series by series in the order drawn, which is the order the intent states where it has one, and by period in a series. */
        rows: components["schemas"]["FrameRow"][];
        /**
         * @description The values are ranks, 1 being first. A line chart has rank 1 at the top. A bar chart with no order of its own has rank 1 first. Absent where the values are not ranks, where only some of them are, and where the steps that made them cannot be read.
         * @constant
         */
        ordinal?: true;
        /** @description On a key number whose intent has a change, the change it shows beside its figure. rows then has the row of the figure and those of the two periods compared. Absent where the change has no value, as from a period without data. */
        change?: {
          /** @description The change, in per cent for percent_change and in the unit of the figure for difference. */
          value: number;
          derivation: ("difference" | "percent_change") | (string & {});
          /** @description The two periods compared, from and to. */
          basis: string[];
        };
      };
      /** @description What the component shows and how its figures were made, down to the sources. Stated by the JSON read of one component and on the drawn items of a page read with expand=items, for a component whose select has an intent. Absent in a listing, and on a note, a page, a source card or a citation, where none can be made. A component whose version stores no description can also be without one, where making it takes too long. */
      description?: components["schemas"]["Description"];
      /** @description On a source card or a citation, the sources of the version it stands on, as the version states them in its own citation. Absent where the version states none, and on every other kind. */
      citation?: components["schemas"]["Citation"][];
      /**
       * Format: uri
       * @description On a source card or a citation, the cite_as link of the version it stands on.
       */
      cite_as?: string;
      links?: {
        /** @description The data link of the version the component draws. */
        version_data?: string;
        /** @description The permanent version URL of a citation. */
        version?: string;
        /** @description The shown rows as CSV from GET /v2/components/{id} with format=csv. */
        rows?: string;
        /** @description The image of the published component, from format=png. Absent on a page, which has none. */
        image?: string;
      };
    } & components["schemas"]["ComponentBaseExtensible"];
    /** @description What a component that shows data holds and how its figures were made, in sentences ready to show. A member that is null or absent and named in gaps is unknown. One that is not named there is one the data states none of. A live component's description has the form of any other, and drawn_on and history of the component state what it draws. */
    Description: {
      /** @description The component and the revision that are described. */
      describes: {
        /** @constant */
        kind: "card_revision";
        component_id: components["schemas"]["ComponentId"];
        revision: number;
      };
      /** @description The title of the data the component draws. */
      title: string;
      /** @description One sentence with the latest figure drawn, its series and its period. */
      lead?: string | null;
      /** @description What the component shows. measure and fixed are present only where the component draws a dataset, and a calculation has neither. */
      about: {
        /** @description What the values count. */
        measure?: null | {
          ref?: string;
          label: string;
          definition: string | null;
          at_mint?: components["schemas"]["DescriptionAtMint"];
        };
        /** @description The properties that have one value in the whole dataset, other than those the measure names. */
        fixed?: {
          property: components["schemas"]["DescriptionRef"];
          value: {
            ref?: string;
            label: string;
            definition?: string;
            at_mint?: components["schemas"]["DescriptionAtMint"];
          };
        }[];
        /** @description How much of the version the component draws. */
        drawn: {
          series: number | null;
          period?: components["schemas"]["DescriptionSpan"];
          /** @description Each property that varies in the version, with how many of its values the component draws. values lists them where they are few. */
          dimensions: {
            property: components["schemas"]["DescriptionRef"];
            count: number | null;
            /** @description How many values the version holds. */
            of?: number | null;
            values?: {
              ref: string;
              label: string;
              at_mint?: components["schemas"]["DescriptionAtMint"];
              definition?: string;
              source_codes?: components["schemas"]["DescriptionSourceCodes"];
            }[];
          }[];
        };
        unit: components["schemas"]["DescriptionUnit"];
        source_codes?: components["schemas"]["DescriptionSourceCodes"];
      };
      /** @description The sources of the data, and the dataset that a share divides its parts by. */
      sources: {
        /** @description The source's id in the graph, or the id of a dataset (spec_). */
        ref: string | null;
        label: string;
        at_mint?: components["schemas"]["DescriptionAtMint"];
        publisher?: string | null;
        licence?: string | null;
        series?: number | null;
        /** @description Present only where the source is a dataset. */
        content_version?: components["schemas"]["VersionId"];
        /** @description The link to the source's node in the graph. */
        documentation?: string;
        /** @description The link to the version of the dataset. */
        description?: string;
      }[];
      /** @description How recent and how complete the figures drawn are. */
      freshness: {
        latest_period: string | null;
        series_reaching_it: number | null;
        estimated_values: number | null;
        provisional_values: number | null;
        /** @description The periods for which a source held only part of the data when it was read. */
        partial_periods?:
          | {
              source: components["schemas"]["DescriptionRef"];
              period: string;
            }[]
          | null;
        inputs?: components["schemas"]["DescriptionInput"][];
      };
      /** @description What was done to the data, in order, from the datasets read to the figures drawn. The steps of a calculation under this one come first. */
      steps: components["schemas"]["DescriptionStep"][] | null;
      /** @description How to cite the figures. */
      cite: {
        title: string;
        /** @description The citation in one line. */
        text: string;
        id?: components["schemas"]["SpecId"];
        content_version?: components["schemas"]["VersionId"];
        /** Format: date */
        retrieved?: string;
        /** @description The link to the version drawn. */
        data?: string;
        component_id?: components["schemas"]["ComponentId"];
        revision?: number;
        /** @description The datasets a calculation was made from. Present, with one or more, on every component that draws a calculation, and absent on every other. A client tells by it whether DFO computed the figures. */
        inputs?: components["schemas"]["DescriptionInput"][];
      };
      /** @description What to keep in mind. A caveat that repeats one of the component's warnings has the code of that warning as its kind and its detail as its text, and appears once. A warning that the figures are not in the unit stated for them, unit_not_as_stated or unit_conversion_unavailable, is always among the caveats. */
      caveats: {
        /** @description What the caveat is about. A client shows the text of a kind it does not know. */
        kind:
          | (
              | "estimated"
              | "provisional"
              | "break_in_series"
              | "coverage_gap"
              | "reporters_summed"
              | "reporters_combined"
              | "change_left_out"
              | "places_or_donors_overlap"
              | "official_donors_read"
              | "deflator_projected"
              | "currency_unmapped_omitted"
              | "deflator_missing_omitted"
              | "withheld_by_registry"
              | "un_system_unavailable"
              | "unit_conversion_unavailable"
              | "unit_not_as_stated"
            )
          | (string & {});
        text: string;
        /** @description Whether the caveat concerns the figures themselves. info does not, and every other value does. It is declared for each kind under x-caveat-kinds or x-warning-codes, and a caveat that repeats a warning has the severity of that warning. A severity the client does not know reads as warn. */
        severity: ("info" | "warn" | "degraded") | (string & {});
        series?: components["schemas"]["DescriptionRef"][];
        entities?: components["schemas"]["DescriptionRef"][];
        periods?: string[];
        /** @description The id of the step the caveat is about. */
        step?: string;
        reason?: string;
        count?: number;
      }[];
      /** @description The members that are unknown, as dotted paths into this description. An item of a list is named by its place from 0, and a step by its id. A version with no stored description has steps without counts, and each count it lacks is named here. */
      gaps: string[];
      built_from: {
        facts_schema: number;
        /** @description An id that changes when the names or definitions used change. */
        vocabulary: string;
      };
    };
    /**
     * @description Present where the name is the one stored when the data was prepared.
     * @constant
     */
    DescriptionAtMint: true;
    /** @description The codes under which the sources publish the figures drawn. exact is true where the code covers all of them. */
    DescriptionSourceCodes: {
      provenance: string;
      code: string;
      /** @constant */
      exact?: true;
    }[];
    /** @description A named thing. label is absent only within a step, where the name is unknown. */
    DescriptionRef: {
      ref: string;
      label?: string;
      at_mint?: components["schemas"]["DescriptionAtMint"];
    };
    DescriptionSpan: {
      start: string;
      end: string;
      grain?: string;
    };
    /** @description The unit of the figures, the same one the rows name. A ratio states its numerator and its denominator and no label of its own. Null where the data declares none, though the rows can name one, and where the rows are in several units. */
    DescriptionUnit: {
      ref?: string;
      label?: string;
      at_mint?: components["schemas"]["DescriptionAtMint"];
      /** @description The ISO 4217 code of the money. */
      currency?: string;
      prices?: ("current" | "constant") | (string & {});
      /** @description The year whose prices constant prices are in. */
      base_year?: number;
      deflation_basis?: string;
      numerator?: components["schemas"]["DescriptionUnitSide"];
      denominator?: components["schemas"]["DescriptionUnitSide"];
    } | null;
    /** @description One side of a ratio, a unit or the variable it counts. */
    DescriptionUnitSide: {
      ref?: string;
      label?: string;
      at_mint?: components["schemas"]["DescriptionAtMint"];
      /** @description The ISO 4217 code of the money. */
      currency?: string;
      prices?: ("current" | "constant") | (string & {});
      /** @description The year whose prices constant prices are in. */
      base_year?: number;
      deflation_basis?: string;
      stat_var?: string;
    };
    /** @description A dataset that was read, at the version that was read. */
    DescriptionInput: {
      id: components["schemas"]["SpecId"] | null;
      content_version: components["schemas"]["VersionId"];
      /** @description The name of the dataset. For what a calculation reads, it is the name that the calculation's build gave it, which can differ from the dataset's title today. */
      label?: string;
    };
    /** @description One step. text is its sentence, and the other members are the facts the sentence states. A client that does not know an op, or a member, shows the text. */
    DescriptionStep: {
      id: string;
      op: string;
      text: string;
      input?: components["schemas"]["DescriptionStepInput"];
      /** @description What a step with more than one input reads, by role, such as numerator and denominator. */
      inputs?: {
        [key: string]: components["schemas"]["DescriptionStepInput"];
      };
      /** @description The variable the step writes. */
      stat_var?: string;
      policy?: string;
      params?: Record<string, never>;
      options?: Record<string, never>;
      /** @description How much the step kept, by what is counted, such as entities and periods. */
      kept?: {
        [key: string]: number;
      };
      /** @description What the step left out, with how much and why. */
      left_out?: {
        reason: string;
        count: number;
        of: ("entities" | "periods" | "entity_periods" | "pooled_entities") | (string & {});
        role?: string;
        unranked_members?: number;
        undeclared_totals?: number;
      }[];
      /** @description How many entities the figure of each period covers. */
      period_coverage?: {
        period: string;
        entities: number;
      }[];
      /** @description How many of the periods each ranked entity has. */
      entity_coverage?: {
        entity: components["schemas"]["DescriptionRef"];
        periods: number;
        of: number;
      }[];
      /** @description The source that was read where several state the same figures, and those left aside. */
      choice?: {
        chosen: components["schemas"]["DescriptionRef"];
        others: components["schemas"]["DescriptionRef"][];
        ranking: string[];
      };
      /** @description How many variables were added. variables is empty where they have no names to show. */
      summed?: {
        count: number;
        variables: components["schemas"]["DescriptionRef"][];
      };
      /** @description The entities that each side of a comparison holds, by role and then by property. */
      sides?: {
        [key: string]: {
          [key: string]: string;
        };
      };
      /** @constant */
      reporters_summed?: true;
      reporters_combined?: number;
      converted_from?: components["schemas"]["DescriptionUnit"];
      unit?: components["schemas"]["DescriptionUnit"];
    };
    /** @description The dataset a step reads, or the id of the earlier step whose result it reads. */
    DescriptionStepInput: string | components["schemas"]["DescriptionInput"];
    /** @description The title of a component as a request gives it. */
    ComponentTitle: string;
    /** @description The text of a component as a request gives it. */
    ComponentText: string;
    /** @description The members that a component has in a create, whether it is made by itself or as an item of a page. */
    ComponentRequestBase: {
      /** @description How a line or bar component is shown. Leave it out to show the component as its kind. It changes neither the rows nor the image, which draws the chart by its kind. A view on another kind answers 400 request_invalid at /view. */
      view?: components["schemas"]["ComponentView"];
      title?: components["schemas"]["ComponentTitle"];
      text?: components["schemas"]["ComponentText"];
      source?: components["schemas"]["ComponentSourceRequest"];
      /** @description What the component shows of its source. Leave it out for a titled chart of the whole dataset, or its plain rows on a version that such a chart cannot draw. The component then has no select in a response, and what it shows is chosen again on each version it moves to. An empty object asks for the plain rows. A key number that would show several series answers 422 binding_invalid. */
      select?: components["schemas"]["ComponentSelect"];
      /**
       * @description true by default, which is also what makes the component readable by its id. An unpublished component is readable only by its owner. A citation takes no published member.
       * @default true
       */
      published?: boolean;
    };
    /** @description An existing component, shown on the page as this item states it. The item is the component itself where it states nothing else than the component has. A title, text or view that differs, or a note, makes a copy with that change, on the same source and selection, in the same request. So does live, on the same dataset without a version. The caller owns the copy, which is published when the component is and never listed, and it counts as a component made. Anyone who can read a component can copy it, and the component does not change. Only its owner can save a component's drawing on a page, so an item that saves another owner's is a copy too. A page or a citation is never copied, and an item that needs a copy of one answers 400 request_invalid. */
    ComponentShownRequest: {
      from: components["schemas"]["ComponentId"];
      /** @description The component's current revision. Another one answers 400 request_invalid with cause item_changed at the item. */
      revision: number;
      /**
       * @description Saves the item on the page at that revision and at the version the component draws now, which a copy names in its source. A note or a page has no version and is saved at its revision. Without it the item follows the component. A component with a source and no drawing answers 400 request_invalid with cause item_undrawn at the item.
       * @constant
       */
      saved?: true;
      /**
       * @description Makes the item follow its dataset. A component whose source names a version stays on it, so the item is a copy whose source names the dataset alone, drawn on the latest version. A component without a version in its source follows its dataset already, and is shown itself unless its words or view differ. A component without a source, as a note or a page is, answers 400 request_invalid at /items/N/live, N the item's place from 0. An item is saved or live. One with both answers 400 request_invalid at the item.
       * @constant
       */
      live?: true;
      /** @description Left out, the title is the component's. A title that differs from it is a ComponentTitle. One equal to it can be longer, as a component mapped from a v1 card holds it. */
      title?: string;
      /** @description Stands in place of the component's text. Left out, the text is the component's. A text that differs from it is a ComponentText. One equal to it can be longer, as a component mapped from a v1 card holds it. */
      text?: string;
      /** @description Words of the page's author, which stand after the component's text, one empty line between them, or alone where it has none. The two together are a ComponentText, and a note that makes them longer answers 400 request_invalid at /items/N/note, N the item's place from 0. An item has a text or a note. One with both answers 400 request_invalid at the item. */
      note?: string;
      /** @description Left out, the view is the component's. The kind of a component without a view is the view it is shown by. */
      view?: components["schemas"]["ComponentView"];
    };
    /** @description A component created as an item of the page that states it. Its text is its own, so it takes no note. */
    ComponentItemRequest: {
      kind: ("line" | "bar" | "key_number" | "table" | "note" | "source") | (string & {});
      /**
       * @description Saves the item on the page as it is made, at its first revision and the version it draws. Without it the item follows the component.
       * @constant
       */
      saved?: true;
    } & components["schemas"]["ComponentRequestBase"];
    /** @description {} fixes the component. */
    ComponentFixRequest: {
      /**
       * @description For a page only. Refuses the fix with 400 request_invalid where an item, one in a nested page included, would stay live. Unavailable items with saved revisions count as fixed. The page it saves reads live false.
       * @constant
       */
      require_snapshot?: true;
    };
    /** @description A revision's editing state. listed is set only by a first-party token. */
    ComponentCreateRequest: {
      kind: components["schemas"]["ComponentKind"];
      /** @description The items of a page in order. Each is the id of a component, which the item follows, a component shown as the item states it, or a new one. On a published page every item is published. One that is not answers 400 request_invalid with cause item_unpublished at /items/N, N its place from 0. An unpublished page also takes its owner's unpublished components. A component the request makes counts by its own published, which a copy has from its original. */
      items?: (
        | components["schemas"]["ComponentId"]
        | components["schemas"]["ComponentShownRequest"]
        | components["schemas"]["ComponentItemRequest"]
      )[];
      /** @description For a page only. How its cards are laid out, one entry per item, in item order. Leave it out to state no layout. Another number of entries than items, or a layout on another kind, answers 400 request_invalid at /layout. */
      layout?: components["schemas"]["ComponentLayoutCardRequest"][];
      /** @description Puts a published component in the Library listing. Set and changed only by a first-party token. Another token that sends it answers 403 forbidden. */
      listed?: boolean;
    } & (components["schemas"]["ComponentRequestBase"] & unknown & unknown);
    /** @description A merge patch of a revision's editing state. listed is changed only by a first-party token. A revise cannot change kind, and a patch that sends a different kind answers 400 request_invalid at /kind. The chart tool sends no kind. */
    ComponentPatch: {
      /** @description The component's own kind only. A different kind answers 400 request_invalid. */
      kind?: components["schemas"]["ComponentKind"];
      /** @description The new view of a line or bar component, or null to remove it, which shows the component as its kind again. It changes neither the rows nor the image, which draws the chart by its kind. A view on another kind answers 400 request_invalid at /view. */
      view?: components["schemas"]["ComponentView"] | null;
      /** @description The new title, or null to remove it. An empty title answers 400 request_invalid at /title. */
      title?: components["schemas"]["ComponentTitle"] | null;
      /** @description The new text, or null to remove it. */
      text?: components["schemas"]["ComponentText"] | null;
      source?: components["schemas"]["ComponentSourceRequest"];
      select?: components["schemas"]["ComponentSelect"];
      /** @description The new items of a page in order. An item a published page adds is published, and so is every item of a page that a patch publishes. One that is not answers 400 request_invalid with cause item_unpublished at /items/N, N its place from 0 on the page after the patch, and params.items lists every item at fault. An item the page had already, or one withdrawn since, keeps its place. */
      items?: components["schemas"]["ComponentId"][];
      /** @description The new layout of a page, one entry per item the page has after the patch, in item order, or null to remove it. A patch that changes items, their number or their order and sends no layout removes the stored one. Any other patch keeps it, and so does a fix. Another number of entries than items, or a layout on another kind, answers 400 request_invalid at /layout. */
      layout?: components["schemas"]["ComponentLayoutCardRequest"][] | null;
      published?: boolean;
      listed?: boolean;
    };
    OptionPage: {
      /** @description Empty with partial false when the axis has nothing to pick; for a constraint slot, no code found for it gives rows for the dataset's entities and years. */
      items: components["schemas"]["OptionItem"][];
      /** @description true when a read behind the listing was cut, on every page of that listing, when the edit check of an item on this page went unanswered, or when the page left figures out because the withdrawals could not be read. Each of an item's edits was checked and posts to POST /v2/datasets as it is; an item with none has no edit to offer. A partial page answers Cache-Control no-store, and a reread can list other items, so a listing is complete only when a walk of its pages finds partial false on every one. */
      partial: boolean;
      next_page_token?: string;
      /** @description On a page of provider, recipient or place, the edit that leaves the role unstated, clearing its members or its open_roles entry, ready to post to POST /v2/datasets. Absent when the dataset states no such role, on every other role, and where POST /v2/datasets refuses the edit. */
      clear?: components["schemas"]["Edit"];
      /** @description Why the page leaves figures out. observations_withdrawn says the dataset's published figures are withdrawn, so no option has coverage or rows, and axis=currency and axis=base_year list none. withdrawal_check_failed says that the withdrawals could not be read, so the page is the same, or, naming no dataset, that a fault left some options without coverage and rows. An option of an entity role or a constraint slot whose edit gives a withdrawn dataset has neither coverage nor rows, and its page has no warning for that. The years of a currency are those the listed dataset converts, so they stay while the dataset its edit gives is withdrawn. */
      warnings?: components["schemas"]["Warning"][];
    };
    VersionPage: {
      items: components["schemas"]["VersionRef"][];
      next_page_token?: string;
    };
    RowPage: {
      /** @description At most page_size rows, in frame order. */
      items: components["schemas"]["FrameRow"][];
      next_page_token?: string;
    };
    /** @description One row of a version's facts preview. Each role of the dataset is a member holding the entity's label, such as provider Germany. variable is the variable's label, present only when the rows hold two or more variables. part_value and whole_value are the two amounts of a share and no role. */
    PreviewRow: {
      period: string;
      value: number | null;
      variable?: string;
      /** @description The amount that a share divides, in amounts_unit. Present only where the version states amounts_unit. Null on a row that no division gave. */
      part_value?: number | null;
      /** @description The amount that a share divides by, in amounts_unit. Present and null where part_value is. */
      whole_value?: number | null;
    } & {
      [key: string]: string | number | null;
    };
    /** @description One row of a version, with the columns of its Parquet and CSV files, as format=json pages of getData and a component's payload.rows serve it. A format=json page has the names read when the version was built, or when a repair or a later build wrote its files again. A component's names are read from the graph when the component is served, so after a graph release they can differ from the version's files. stat_var is the variable's id without the `dcid:` prefix the frame file gives it, and stat_var_label its name. Each role of the dataset, such as financingProvider or financingRecipient, is a column holding the entity's node id, beside <role>_label, <role>_code, the entity's published code, <role>_code_system, the system that code is in, and the party columns <role>_party_kind, <role>_type, <role>_party_class and <role>_party_whole. The facet columns, such as unit, measurementMethod and provenance, each have a <column>_label. A row of a file or of a format=json page also has a column for each property that its variables are broken down by, such as crsPurpose, with its code, beside <property>_label, and currency, price_basis and base_year. A component's rows have none of these, name a derived version's column of codes stat_var_<property>, and give a converted or composed unit as its JSON text. A column the client does not know is a further dimension of the row. */
    FrameRow: {
      /** @description The variable's id, such as Amount_EconomicActivity_ODA. */
      stat_var: string;
      /** @description The variable's name in the graph. Null where the graph has no name for it. */
      stat_var_label: string | null;
      time_period: string;
      value: number | null;
      /** @description The amount that a share divides, in the amounts_unit of the version. Present only on the rows of a version that states amounts_unit. Null on a row that no division gave. A component's rows and the frame file leave it out, a calculation cannot read it, and rows_sha256 does not cover it. It is no dimension of the row. */
      part_value?: number | null;
      /** @description The amount that a share divides by. Present and null where part_value is. */
      whole_value?: number | null;
      /** @description The unit's code, such as CurrencyEUR. For a quotient, the codes of both sides with a slash between, such as USDollar/Count_Person. Null for a unit that has no code. */
      unit?: string | null;
      /** @description The ISO 4217 code of the currency the value is in, and for a quotient of money the currency of what is divided. Null for a value that is no money, a ratio of two amounts in one unit, and a currency with no code. */
      currency?: string | null;
      /** @description current or constant, the prices that amount is at. Null where the data does not state them. */
      price_basis?: string | null;
      /** @description The year whose prices constant prices are in. Null where it is not known. */
      base_year?: number | null;
      measurementMethod?: string | null;
      provenance?: string | null;
      status?: string | null;
      /** @description The unit's name, such as Constant 2023 US dollars. For a quotient of two amounts of money, Ratio where both are in one currency at the same prices and base year, else the units of both sides in words, such as Current PPP international dollars per Person, where a side is in another unit than `unit` names, else the prices of both where they are the same. Null where the graph has no name for it and for any other composed unit, whose unit states both sides. */
      unit_label?: string | null;
      /** @description The method's name in the graph. Null where the graph has no name for it. */
      measurementMethod_label?: string | null;
      /** @description The source's name in the graph. Null where the graph has no name for it. */
      provenance_label?: string | null;
    } & {
      [key: string]: (string | null) | (string | null);
    };
    MemberPage: {
      items: {
        id: components["schemas"]["NodeId"];
        label: string;
        /** @description Published code for code relations. */
        code?: string | null;
        /** @description Parent node for code relations. */
        parent?: string | null;
      }[];
      /** @description Total entries when the listing is held in full. */
      count?: number;
      gaps?: string[];
      next_page_token?: string;
    };
    ComponentPage: {
      /** @description The components, each as GET /v2/components/{id} serves it. */
      items: components["schemas"]["Component"][];
      next_page_token?: string;
    };
    ServiceDocument: {
      release?: components["schemas"]["ReleaseId"];
      /** @description preview or stable. While it reads preview, /v2 can change without the Compatibility notice period, and the 180 days of notice apply from the release whose stability reads stable. A value the client does not know reads as preview. */
      stability: ("preview" | "stable") | (string & {});
      formats: string[];
      /** @description The request bounds of x-input-bounds, as numbers. */
      caps: {
        [key: string]: number;
      };
      /** @description The limits per tier of x-limits, by tier, and the response caps a client can size against. */
      limits: {
        /** @description The most parts an answer has. */
        answer_parts: number;
        /** @description The most series a version's facts list in one body. */
        series_page: number;
        /** @description The grammar of a scope option id, as a regular expression. */
        scope_option_id: string;
      } & {
        [key: string]: {
          [key: string]: {
            [key: string]: number;
          };
        };
      };
      /** @description What search holds, and questions to ask it. Left out where the deployment serves no search, or has no catalogue loaded. */
      catalogue?: {
        /** @description The published catalogue the counts and examples come from. */
        version: string;
        counts: {
          /** @description The statistical variables search can serve. */
          indicators: number;
          datasets: number;
          publishers: number;
          /** @description The countries with data. */
          countries: number;
          /** @description The donors with aid data. A total of several donors is not counted. */
          donors: number;
          /** @description The recipients with aid data. A total of several recipients is not counted. */
          recipients: number;
          /** @description The first and last year with aid data. Left out when there is none. */
          aid_years?: {
            from: number;
            to: number;
          };
        };
        /** @description Questions that have an answer, each about one country. */
        examples: {
          /** @description The words to send to POST /v2/search/resolve. */
          question: string;
          /** @description The country the question is about. */
          place: string;
        }[];
      };
      /** @description The operations deprecated now, each with its sunset. Empty when none is. */
      deprecations: {
        href: string;
        method: string;
        /** Format: date-time */
        deprecated_at: string;
        /** Format: date-time */
        sunset_at: string;
        /** @description The href of the operation to use instead, where there is one. */
        replacement?: string;
      }[];
    };
    /** @description Why one item of a page is refused in a write, or left as an id in a read of the page's drawings. The members are those of the Problem that the item alone would answer. In a read that is the problem of the item read by itself. */
    ItemProblem: {
      /** @description The item, as /items/3 for the fourth, or its member at fault, as /items/3/title. */
      pointer: string;
      code: string;
      action: components["schemas"]["Action"];
      /** @description Narrows the code where x-problem-registry lists causes for it. */
      cause?: string;
      detail?: string;
      params?: components["schemas"]["ProblemParams"];
      /** @description The requests that follow for this item, such as the rebuild of an expired version. */
      next?: components["schemas"]["NextRequest"][];
    };
    /** @description JSON-RPC 2.0. Only the tool call is modelled, and only to name the tools. */
    McpRequest: {
      /** @constant */
      jsonrpc: "2.0";
      id?: string | number;
      method: string;
      params?: {
        name?:
          | ("search" | "refine" | "get_data" | "run_steps" | "chart" | "describe" | "get_skill")
          | (string & {});
        arguments?: Record<string, never>;
      };
    };
    /** @description structuredContent of get_data. The facts page from a version request, the answer from POST /v2/search/resolve or the job from GET /v2/jobs/{id}. For a dataset and a version, and after a job, the facts from GET /v2/datasets/{id}/versions/{cv}. */
    McpGetDataResult:
      | components["schemas"]["McpFacts"]
      | components["schemas"]["McpAnswer"]
      | components["schemas"]["Job"];
    /** @description The MCP page of an answer, the answer with three things left out. In a part it keeps the first alternative of every relation and, of the scope relation, the active option of every axis, and leaves out the other alternatives. It leaves out about and rows on the alternatives it keeps, and it leaves out open_axes. The text says how many alternatives a part has beyond those shown. The full answer is the HTTP body of POST /v2/search/resolve. A page over the cap of 6,000 characters is cut until it fits, in this order. Assumption and departure detail goes first. Then the alternatives of later parts go, last part first, and each such part has alternatives_truncated true. Then later parts are reduced to status, dataset id and sentence, last part first. The first part is never reduced. */
    McpAnswer: {
      release: components["schemas"]["Answer"]["release"];
      question: components["schemas"]["Answer"]["question"];
      status: components["schemas"]["Answer"]["status"];
      sentence?: components["schemas"]["Answer"]["sentence"];
      parts: [components["schemas"]["McpPart"]];
      refusal?: components["schemas"]["Answer"]["refusal"];
      warnings?: components["schemas"]["Answer"]["warnings"];
      guides?: components["schemas"]["Answer"]["guides"];
      next?: components["schemas"]["Answer"]["next"];
      as_of?: components["schemas"]["Answer"]["as_of"];
      route?: components["schemas"]["Answer"]["route"];
    } & unknown;
    /** @description A part on the MCP page of an answer, with one alternative of every relation and the active scope option of every axis. A part whose alternatives the cut removed has alternatives_truncated true. */
    McpPart: {
      status: "McpPart";
    } & (Omit<components["schemas"]["PartExtensible"], "status"> & {
      alternatives?: unknown & unknown & unknown & unknown & unknown & unknown & unknown;
    });
    /** @description A later part the cut reduced to status, dataset id and sentence, keeping alternatives_truncated. Never the first part. */
    McpReducedPart: {
      index: number;
      status: ("definite" | "candidates" | "no_data" | "unsupported") | (string & {});
      dataset?: {
        id: components["schemas"]["SpecId"];
      };
      sentence?: string;
      /** @constant */
      alternatives_truncated?: true;
    };
    /** @description The same page the text shows, five series, series_total, the page token, coverage, unit, citation, warnings, ids, file links and a next bound to the version. It leaves out preview and trace, which are at the facts link. The page fits in 6,000 characters. */
    McpFacts: {
      files?: components["schemas"]["Files"];
      retention?: components["schemas"]["Retention"];
      expires_at?: components["schemas"]["RetentionExpiresAt"];
      series?: unknown;
      preview?: never;
      trace?: never;
    } & components["schemas"]["VersionFactsBaseExtensible"];
    /** @description The members of a component that a read and the answer to a write both state. */
    ComponentBaseExtensible: {
      id: components["schemas"]["ComponentId"];
      /** @description The component's kind. A kind the client does not know is a component it shows by its links.image, or by id alone. */
      kind: components["schemas"]["ComponentKind"];
      /** @description How a line or bar component is shown. Absent when none is stored, and the component is then shown as its kind. A view the client does not know is shown as the kind too. The selection, the rows, the CSV and the drawing are those of the kind whatever the view, and so is the image, which draws the chart by its kind. A client that shows a chart as a table lays out the table itself. */
      view?: components["schemas"]["ComponentView"];
      revision: number;
      /** @description The title as stored. A create or patch takes 1 to 120 characters. A component mapped from a v1 card or share keeps that card's or share's title whole, which can be longer. */
      title?: string;
      /** @description The text as stored. A create or patch takes at most 1000 characters. A component mapped from a v1 card keeps that card's text whole, which can be longer. */
      text?: string;
      source?: components["schemas"]["ComponentSource"];
      select?: components["schemas"]["ComponentSelect"];
      /** @description How the author of a page laid out its cards, one entry per item, in item order. Absent when the revision has none, and on every other kind. The first card starts a line whatever its place. A line wider than the reader's screen wraps, and a narrow screen shows one column in item order. A withdrawn or unpublished item keeps its entry, so the cards around it keep their places and sizes. A client may ignore the layout and show the items in one column. */
      layout?: components["schemas"]["ComponentLayoutCard"][];
      /** @description On every page and on no other kind. true when an item recorded in this revision of the page has no fixed revision, so the page can show a change made after its own revision. An item that is a page at a fixed revision also counts when an item recorded in that revision has none, at any depth. Notes count, and so do withdrawn and unpublished items. false when every item has a fixed revision, and on an empty page. The value of a revision never changes. A fix with require_snapshot true succeeds only when the page it saves reads false. */
      live?: boolean;
      /** @description The short code of a page's address on the website, /s/{share_code} and /embed/{share_code}. It never changes. A page made from a v1 share has the id of that share. Absent on every other kind, on a page stored before pages had codes, while a change to the v1 share has not reached the page made from it, and where that share shows a note, title or view set on a card, a text card, a card stored by its values, or a theme, none of which a page holds. The address of a page without it has the id of the page. */
      share_code?: string;
      revisions: {
        revision: number;
        /** Format: date-time */
        created_at: string;
        version?: components["schemas"]["VersionId"];
      }[];
      published: boolean;
      listed: boolean;
      /** Format: date-time */
      created_at: string;
    };
    /** @description The version the component draws, which is not part of a revision. A live component keeps the version it draws on until its dataset's latest_version moves. A component that fails the pass keeps its version and reports the reason in fallback. */
    ComponentDrawnOnExtensible: {
      version: components["schemas"]["VersionId"];
      /**
       * Format: date-time
       * @description When the component started drawing that version.
       */
      since?: string;
      /** @description Present while the component keeps a version because the pass could not move it. The reason is one value of a closed set, one per failed check. Null or absent when the component drew its latest version. */
      fallback?: null | {
        wanted: components["schemas"]["VersionId"];
        /** @description labels_unreadable means the labels of the wanted version's rows could not be read, so the component keeps its old drawing, and the pass tries it again only after those rows change. */
        reason:
          | ("value_unmatched" | "limit_exceeded" | "version_incompatible" | "labels_unreadable")
          | (string & {});
      };
    };
    /** @description Split by status, each with the members it requires. A part of any status may have alternatives. Only a definite part has open_axes and licence. A part whose status the client does not know is one it cannot read, and is not a part with no data. The client shows its sentence where it has one and still reads the other parts. */
    PartExtensible:
      | components["schemas"]["PartDefinite"]
      | components["schemas"]["PartCandidates"]
      | components["schemas"]["PartNoData"]
      | components["schemas"]["PartUnsupported"]
      | UnknownPart;
    /** @description The values the problem names, read by the same parser as a refusal's params. unauthenticated with cause build_over_anonymous_cap carries rows_estimated and cap where the build is over the rows an anonymous caller may build, and requests_estimated and requests_cap where it is over the source requests. derive_step_invalid with cause series_counted_twice, stock_added_over_years or share_part_outside carries step, inputs and members, amounts, period and periods where it has them, and others. With cause period_ends_before_it_starts it carries step, from and to. */
    ProblemParamsExtensible: {
      frame_reason?: string;
      share_issues?: {
        pointer: string;
        member?: string;
      }[];
      /** @description On allowance_exhausted, the daily allowance that is spent, by its name in the limits of GET /v2. answer counts the parts of answers. build counts the builds that version requests start. write counts the datasets sent to POST /v2/datasets. read-heavy counts the reads that search or draw, such as the options of a dataset and the reads of components. file_redirects counts the links to files. component_writes counts the components made, changed and fixed. cite counts the citations made. call counts the metered requests made with an account's API keys, or with one key that has a daily cap. */
      allowance?:
        | (
            | "answer"
            | "build"
            | "write"
            | "read-heavy"
            | "file_redirects"
            | "component_writes"
            | "cite"
            | "call"
          )
        | (string & {});
      rows_estimated?: number;
      cap?: number;
      requests_estimated?: number;
      requests_cap?: number;
      /** @description The as of the step at fault. It is the last step where the build could not tell which. */
      step?: string;
      /** @description The names of the inputs that have the series at fault. */
      inputs?: string[];
      /** @description The series at fault. Of two that share amounts, the first includes the second where one does. Of a share, the first is the part and the second the total, which are one node twice where the two sides have the same series. Of an amount at one date there is one, or a second where one of the years is of a series inside it. Of one amount that two of the sums added to each other both have there is one. Each is a node of the graph under its own name, which can differ from what detail calls the amount and has no place or party, so a client uses members for ids and shows amounts or detail. */
      members?: components["schemas"]["LabelledNode"][];
      /** @description The amounts that detail names, in its words and with its quotation marks, each with its place or party where detail gives one. They are in the order of members, but can be more or fewer: one series of two donors is one member and two amounts, and a series inside another can be a member that detail does not name. A side of a share without a name of its own is called by its place, such as the denominator. Absent where detail names no amount, as where it says two series. */
      amounts?: string[];
      /** @description With rate_coverage_gap at constant prices, every base year at which the same rows convert, as ascending spans of first and last year, as a refusal's params state it. Empty where none does, as for a dataset whose own years lack a rate. */
      base_years?: {
        from: number;
        to: number;
      }[];
      /** @description A period of the amounts at fault. */
      period?: string;
      /** @description The first year of the period of the step at fault, as a build found it from the latest period of the inputs. */
      from?: string;
      /** @description The last year of the period of the step at fault. */
      to?: string;
      /** @description Every period of one amount that two of the sums added to each other both have, or the first two of the years added of an amount at one date. Absent for a share and for two series. */
      periods?: string[];
      /** @description The id of the calculation with the fault, where that is an input or one under it. step, inputs and others are then those of its definition. pointer is the input of the posted definition that is, or reads, that calculation. */
      dataset?: string;
      /** @description The first fault of each other kind in the same steps, since a build checks for two series that share amounts, for years added of an amount at one date, and for a share of a total without its part. A build after an edit can find another of a kind. Each has the cause, detail, pointer and params that a problem about it alone would have. */
      others?: {
        cause: string;
        detail: string;
        pointer?: string;
        params: {
          step: string;
          inputs: string[];
          members: components["schemas"]["LabelledNode"][];
          amounts?: string[];
          period?: string;
          periods?: string[];
        };
      }[];
    };
    RetentionRuleExtensible: unknown;
    /** @description What a version states of its rows and of how they were made, on a version request, on GET /v2/datasets/{id}/versions/{cv} and in a tool's answer. */
    VersionFactsBaseExtensible: {
      id: components["schemas"]["VersionId"];
      dataset: components["schemas"]["DatasetRef"];
      /**
       * Format: uri
       * @description The link to cite the version by, /v/{cv} on the public site the service is configured with, such as https://developmentfinance.org/v/cv_... in production. CITATION.cff, README and datapackage.json in the bundle print it.
       */
      cite_as?: string;
      /** @description The citation of the version in one line, such as OECD DAC2A (2026), via the Development Finance Observatory. Its year is that of the data. It does not have the texts that publishers ask for, which citation states as attribution. Absent where the version states no citation. */
      cite_text?: string;
      /** Format: date-time */
      built_at: string;
      data_built_at?: components["schemas"]["DataBuiltAt"];
      release?: components["schemas"]["ReleaseId"];
      /** @description A short name for the version, for a heading, a list or a file. It names the measure and the parties, and two versions can have the same one. Use sentence to tell versions apart. Of a derived version, what its last step does and to what, such as Ranked recipients by gross ODA, keeping the top 10. Absent where the build could not write it, and on a version built before versions had a title, whose sentence is its short name. */
      title?: string;
      /** @description What the version holds, complete enough that two datasets with different rows read differently. Of a base version, its title, the years, the unit, the sources, what of a provider's aid the figures count, and what the title leaves out, such as the members of a long list. Of a derived version, its last step with every choice it makes, the years, the unit, the steps before it and the sentence of each dataset it reads. The build writes it once, and every read of the version gives the same. Absent where the build could not write it. */
      sentence?: string;
      /** @description The SHA-256 of the canonical row bytes alone. It says whether the rows changed across versions and across a rebuild. Two derived versions with identical rows and different inputs have different ids and the same rows_sha256. */
      rows_sha256?: string;
      coverage: components["schemas"]["Coverage"];
      /** @description One entry per line of the rows, in frame order, at most limits.series_page a body. Later ones are paged by next_page_token. An estimate continuation of a line, rows a source states as estimated beside the reported rows they continue, folds into the entry of the line it continues, in a base version and in a derived version whose inputs' base versions recorded the continuation, so series_total and coverage.series count the folded entry once. */
      series: components["schemas"]["Series"][];
      series_total: number;
      /** @description The one unit that every row is in, the same value as description.about.unit of a component that draws them all. ref is the id that the rows carry. Null where the rows are in several units, or where the data declares none. Absent from a version whose build did not state it, which says nothing of its units. */
      unit?: components["schemas"]["DescriptionUnit"];
      /** @description The unit of part_value and whole_value, the two amounts that each row of a share was divided from. Present only on a derived version whose rows are those of a share among its own steps. The last step is the share, or a filter, or a rank that gives values of one period each, with only such filters and ranks between. Its preview and its files then have the two amounts as columns. Absent after any other step, after a rank by a value over several periods or one that gives positions, and where the share is a dataset that the version reads as an input. Null where the data declares no unit for them, or the two sides name theirs in other words. */
      amounts_unit?: components["schemas"]["DescriptionUnit"];
      /** @description Present when the version has more series than the body lists. GET /v2/datasets/{id}/versions/{cv} with this page_token lists the next ones. */
      next_page_token?: string;
      /** @description The first rows of the version, as a reader sees them. */
      preview?: components["schemas"]["PreviewRow"][];
      /** @description The sources to cite. Of a derived version, those of every base version under it, each once, as the one built last read it. Absent where a version under it states none. */
      citation?: components["schemas"]["Citation"][];
      files: Record<string, never>;
      /** @description Names the dataset's dimensions, such as recipient and sector, and describes the columns for building components. Of a derived version, the columns of its rows other than the period and the variable, as format=frame names them (stat_var_crsPurpose where the other formats have crsPurpose), without a count, and absent where the version has no rows. */
      dimensions?: {
        name: string;
        /** @description The number of members the version holds on the dimension. Absent on a derived version, which does not record it. */
        count?: number;
        /** @description The side of the flow the dimension counts members on, origin or destination. Absent for a dimension on no flow side, such as years. */
        axis?: ("origin" | "destination") | (string & {});
        /** @description The words a sentence names the dimension's members with, such as singular and plural. */
        noun?: {
          singular: string;
          plural: string;
        };
      }[];
      /** @description How a base version was built, rendered at read from the version's recorded manifest. */
      trace?: {
        release: components["schemas"]["ReleaseId"];
        /** @description The sources the build read. */
        sources: {
          source: components["schemas"]["NodeId"];
          /** @description The source revision the build read. */
          revision: string;
          /** @description How the build knew the revision. */
          known_by: string;
        }[];
        /** @description The end of the window the build read, and what set it. */
        window_end?: {
          /** @description The window as the build recorded it, such as {kind all, origin default, start_year 2015, end_year 2016}. A window whose end the clock set states its years alone, without kind and origin. end_year is null when the window is open and starts after the year the build ran in, so the build read every later year its sources have. */
          window: {
            kind?: string;
            origin?: string;
            start_year: number;
            end_year: number | null;
          };
          origin: string;
        };
        /** @description The facet values the build bound. */
        facets: Record<string, never>[];
        /** @description The unit conversions the build applied. */
        conversions?: Record<string, never>[];
      };
      /** @description The cautions of this version. A calculation states those of its own build first, then each caution of its inputs that holds for the rows it reads, once, with the names of those inputs in the warning's inputs. */
      warnings?: components["schemas"]["Warning"][];
      next?: components["schemas"]["NextRequest"][];
      /** @description Of a derived version, the cv_ of each input it read, by input name, rendered at read from the version's recorded inputs. */
      inputs?: {
        [key: string]: components["schemas"]["VersionId"];
      };
      /** @description Of a version of a definition with party_totals left_out, the entries it left out. Of a derived version, the group totals its inputs were read without, empty where there were none. */
      party_totals_left_out?: components["schemas"]["LabelledNode"][];
      /** @description Of a derived version with a growth over a sum, the members that the sum adds in one of the two years compared and has no figure for in the other. One entry for each growth and each place or party the sum adds up. Two entries of one growth count the same rows, so their amounts do not add. Empty where every member has both years. Null where the members are not known, because the rows behind the sum do not tell them apart or cannot be read again. The sum can be a step, or a stored calculation that the growth reads. Absent where the version has no growth over a sum. Where they alter a change enough to misread it, a one_year_members warning says so in words. */
      one_year_members?: components["schemas"]["OneYearMembers"][] | null;
      /** @description What relative periods resolved to. A derived dataset resolves them once for its whole tree by the rule half1, the newest period that at least half of the series of every input that a step with a relative period reads, directly or through the steps under it, hold, and every relative period of the tree counts from it. Two inputs that a step matches by columns are counted as pairs, each with the periods that both sides hold, so the period is one that at least half of the pairs have on both sides, also where one of the two inputs alone is read through a relative period and the other keeps its years. Where a definition or a filter lists 2 to 16 places or parties, the reader names them, and the rule is named1, the newest such period that every one of them has, where it is no more than 5 years older than the one half1 gives. Where half1 gives no period, or one more than 5 years older than the newest any of the named has, it is the newest that all of them with a value in those 5 years have, and the others are left out. A year without a row that counts as zero, in which another series of the input has a row, is one they have, and the rows of that year then state the zero. A longer list, or a role left open, is a group, for which half1 stands. Where no period meets the pairs or the names, the period is the one the rule gives without them, and left_out has the series that lack it. A rebuild resolves them the same way. A version whose tree has no relative period but a growth start the build chose states from alone. */
      resolved_periods?:
        | {
            /** @description The latest period the relative periods count from. */
            period?: string;
            /** @description The rule that chose the period, for a derived dataset half1 or, where every named place or party with a recent value has the period and half1 alone would give another or none, named1. */
            rule?: string;
            /** @description The series that hold no value at the period. A version that is no calculation names a variable without any value there once, and then up to 100 other series, those with the newest last_year first. coverage.held_back counts them all. Absent where the version does not count its series. */
            left_out?: {
              /** @description The input name, in a derived version. Absent where the series is a pair that two inputs were counted in, and where two inputs read its dataset. */
              input?: string;
              label: string;
              /** @description The newest year before the period in which the series has a value. Absent in a derived version, and on a variable without any value at the period. */
              last_year?: number;
            }[];
            /** @description The later period that half1 alone gives, or the newest any of the named has where half1 gives none or one more than 5 years older, where the period is an older one because some of the named places or parties have no value in it. A warning date_coverage_partial names them. */
            newer?: {
              period: string;
              /** @description The ids of each named place or party without a value in that later period, or of each combination of them. */
              without: string[][];
            };
            /** @description The start each growth that states no from started at, by step name, the oldest period at least half the lines of its input hold. A rebuild starts each such growth there. */
            from?: {
              [key: string]: string;
            };
          }
        | unknown
        | unknown;
    };
  };
  responses: {
    /** @description If-None-Match matched. */
    NotModified: {
      headers: {
        ETag: components["headers"]["ETag"];
        /** @description The cache class of the response the request would have had. */
        "Cache-Control": string;
        [name: string]: unknown;
      };
      content?: never;
    };
    /** @description If-None-Match matched a page. */
    PageNotModified: {
      headers: {
        ETag: components["headers"]["ETag"];
        /** @description The cache class of the response the request would have had. */
        "Cache-Control": string;
        Link: components["headers"]["LinkNext"];
        [name: string]: unknown;
      };
      content?: never;
    };
    /** @description If-None-Match matched a component. */
    ComponentNotModified: {
      headers: {
        ETag: components["headers"]["ETag"];
        /** @description The cache class of the response the request would have had. */
        "Cache-Control": string;
        "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
        "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
        "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
        [name: string]: unknown;
      };
      content?: never;
    };
    /** @description RFC 9457 problem. Always no-store. */
    Problem: {
      headers: {
        "Cache-Control": components["headers"]["CacheNoStore"];
        "x-dfo-commit": components["headers"]["DfoCommit"];
        "x-dfo-trace-id": components["headers"]["DfoTraceId"];
        "Server-Timing": components["headers"]["ServerTiming"];
        "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
        "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
        "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
        [name: string]: unknown;
      };
      content: {
        "application/problem+json": components["schemas"]["Problem"];
      };
    };
    /** @description A problem of a component read. A problem to the owner or a curator, answered once the read has resolved who is asking, has the withdrawal validator in ETag and current and is no-store, no-transform, as ComponentProblemETag states. Every other problem has no ETag and is no-store. */
    ComponentReadProblem: {
      headers: {
        "Cache-Control": ("no-store" | "no-store, no-transform") | (string & {});
        ETag: components["headers"]["ComponentProblemETag"];
        "x-dfo-commit": components["headers"]["DfoCommit"];
        "x-dfo-trace-id": components["headers"]["DfoTraceId"];
        "Server-Timing": components["headers"]["ServerTiming"];
        "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
        "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
        "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
        [name: string]: unknown;
      };
      content: {
        "application/problem+json": components["schemas"]["Problem"];
      };
    };
    /** @description A 503 of a component read. A 503 to the owner or a curator, answered once the read has resolved who is asking, has the withdrawal validator in ETag and current, which PATCH and DELETE accept as If-Match, and is no-store, no-transform, as ComponentProblemETag states. Every other 503 has no ETag and is no-store. */
    ComponentReadRetry: {
      headers: {
        "Cache-Control": ("no-store" | "no-store, no-transform") | (string & {});
        ETag: components["headers"]["ComponentProblemETag"];
        "x-dfo-commit": components["headers"]["DfoCommit"];
        "x-dfo-trace-id": components["headers"]["DfoTraceId"];
        "Server-Timing": components["headers"]["ServerTiming"];
        "Retry-After": components["headers"]["RetryAfter"];
        "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
        "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
        "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
        [name: string]: unknown;
      };
      content: {
        "application/problem+json": components["schemas"]["Problem"];
      };
    };
    /** @description The component changed. ETag and current carry the withdrawal validator of the stored state. */
    ComponentEditConflict: {
      headers: {
        "Cache-Control": components["headers"]["ComponentCacheNoStore"];
        ETag: components["headers"]["ComponentETag"];
        "x-dfo-commit": components["headers"]["DfoCommit"];
        "x-dfo-trace-id": components["headers"]["DfoTraceId"];
        "Server-Timing": components["headers"]["ServerTiming"];
        "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
        "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
        "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
        [name: string]: unknown;
      };
      content: {
        "application/problem+json": components["schemas"]["Problem"];
      };
    };
    /** @description RFC 9457 problem with the Bearer challenge. Every 401. */
    ProblemUnauthenticated: {
      headers: {
        "Cache-Control": components["headers"]["CacheNoStore"];
        "x-dfo-commit": components["headers"]["DfoCommit"];
        "x-dfo-trace-id": components["headers"]["DfoTraceId"];
        "Server-Timing": components["headers"]["ServerTiming"];
        "WWW-Authenticate": components["headers"]["WwwAuthenticate"];
        "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
        "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
        "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
        [name: string]: unknown;
      };
      content: {
        "application/problem+json": components["schemas"]["Problem"];
      };
    };
    /** @description RFC 9457 problem unsupported_media_type on a POST, with the media types the route takes. */
    ProblemUnsupportedMediaTypePost: {
      headers: {
        "Cache-Control": components["headers"]["CacheNoStore"];
        "x-dfo-commit": components["headers"]["DfoCommit"];
        "x-dfo-trace-id": components["headers"]["DfoTraceId"];
        "Server-Timing": components["headers"]["ServerTiming"];
        "Accept-Post": components["headers"]["AcceptPost"];
        "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
        "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
        "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
        [name: string]: unknown;
      };
      content: {
        "application/problem+json": components["schemas"]["Problem"];
      };
    };
    /** @description RFC 9457 problem unsupported_media_type on a PATCH, with the media types the route takes. */
    ProblemUnsupportedMediaTypePatch: {
      headers: {
        "Cache-Control": components["headers"]["CacheNoStore"];
        "x-dfo-commit": components["headers"]["DfoCommit"];
        "x-dfo-trace-id": components["headers"]["DfoTraceId"];
        "Server-Timing": components["headers"]["ServerTiming"];
        "Accept-Patch": components["headers"]["AcceptPatch"];
        "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
        "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
        "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
        [name: string]: unknown;
      };
      content: {
        "application/problem+json": components["schemas"]["Problem"];
      };
    };
    /** @description RFC 9457 problem with Retry-After. Every 429 and 5xx, whose codes all have the action retry. */
    ProblemRetry: {
      headers: {
        "Cache-Control": components["headers"]["CacheNoStore"];
        "x-dfo-commit": components["headers"]["DfoCommit"];
        "x-dfo-trace-id": components["headers"]["DfoTraceId"];
        "Server-Timing": components["headers"]["ServerTiming"];
        "Retry-After": components["headers"]["RetryAfter"];
        "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
        "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
        "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
        [name: string]: unknown;
      };
      content: {
        "application/problem+json": components["schemas"]["Problem"];
      };
    };
  };
  parameters: {
    /** @description An identity version 2 spec_ id, or an old id that the id map has, which answers 308 to the same path on its identity version 2 dataset on GET /v2/datasets/{id}, its options, a version request and the versions list. GET /v2/datasets/{id}/versions/{cv} and its data read the version first. Old ids have the same grammars. */
    DatasetPathId: components["schemas"]["DatasetOrOldId"];
    /** @description A cv_ id, or an ocv_ id under an ops_ dataset id, which answers 308 to the dataset the ops_ id maps to. */
    VersionIdPath: components["schemas"]["VersionId"] | string;
    ComponentIdPath: components["schemas"]["ComponentId"];
    /** @description RFC 7240 preferences. wait=N asks to wait up to N seconds, at most 60, and a larger N waits 60. The version request waits 25 s without it, and the job read returns at once. Preferences the route does not honour are ignored, and Preference-Applied names the ones it honoured. */
    PreferWait: string;
    /** @description A random value the caller makes to identify one create. Send a new one for each create, unique and hard to guess, such as a version 4 UUID, and repeat it when retrying that create. It is scoped to the caller, which is the component's owner, or the address of a caller without a token. It lasts 24 hours, or until its create settles when that is later. Signing in changes the caller, so a key sent before a sign-in is new after it, and repeating it under the account token makes a second component. To retry across a sign-in, repeat the create with the guest token and the same key. 200 or 201 returns the component. 410 subject_inactive means the guest's components are moving to the account. Then read GET /v2/components?owner=me with the account token, and send the create again only once the move has finished and the component is not there. A missing or malformed key, or more than one, answers 400 request_invalid. */
    IdempotencyKey: string;
    /** @description One strong tag from a response to a caller who may write the component, its owner or a curator of a public one. It is a read's ETag or a withdrawal validator. A write compares only its stored-state part with the stored component, so a change in labels or drawing alone never refuses a write, and no write draws the component to compare. A tag with no stored-state part, such as the ETag any other reader gets, a stale one, a weak tag, a list or *, answers 412 edit_conflict with the current withdrawal validator in ETag and current. A request identical to one already stored is answered before its tag is compared, as the PATCH, DELETE and fix of a component state. A PATCH, fix or DELETE without If-Match answers 428 precondition_required. When the drawn version has itself expired or been withdrawn, three writes still go through. They are DELETE, a patch that replaces source, and a patch that leaves source, select and items alone and leaves the component unpublished, whether it unpublishes it or it was unpublished already, such as a new title. */
    IfMatch: string;
    IfNoneMatch: string;
    /** @description RFC 9110 content negotiation. text/event-stream preferred over application/json asks for the stream, and any other value, *\/* included, the buffered JSON body. */
    AcceptAnswer: string;
    PageSize: number;
    PageToken: string;
  };
  requestBodies: never;
  headers: {
    CacheStored: "public, max-age=86400";
    CacheShort: "public, max-age=0, must-revalidate, s-maxage=60";
    CacheNoStore: "no-store";
    ETag: string;
    /** @description The commit of the build that answered. Every origin response has it. */
    DfoCommit: string;
    /** @description The facts' entity tag. It is strong on an uncompressed body, and a gzip body carries the same tag weakened (W/"..."). If-None-Match takes either form. */
    VersionETag: string;
    ComponentCacheNoStore: "no-store, no-transform";
    ComponentCacheStored: "public, max-age=60, s-maxage=86400, no-transform";
    /** @description A stored response uses a 60-second browser TTL and a one-day shared-cache TTL. A response with a strong validator includes no-transform. A response to the component's owner or a curator, whose ETag has a stored-state part, is no-store, no-transform whether or not the component is published. */
    ComponentReadCache: string;
    /** @description A strong entity tag, which clients treat as opaque. Two callers may write a component. They are its owner, and a curator, which is a caller whose token has the listed scope, on a public component. Both get a tag with two parts, the component's stored state and the digest of the response body. Any other reader gets the quoted digest of the body for that format, so a change the body does not show, such as an unpublish and a republish, leaves it as it was. Anything that changes the body changes the tag, a fallback note included. A page read with expand=items has a separate tag, from the expanded body. Every component read returns one, an owner's read of an unpublished component included, so no-store component responses have it too. If-None-Match compares the whole tag. The withdrawal validator is the stored-state part alone, as a tag of its own. Every write's answer and a 412 edit_conflict carry it, and so does a problem of a read by the owner or a curator, as ComponentProblemETag states. A response whose tag has a stored-state part is no-store, no-transform on every status, so no shared cache holds one. Responses with this header use no-transform to keep the tag strong. */
    ComponentETag: string;
    /** @description The withdrawal validator of the component's stored state, the same as the problem's current. A read by the owner or a curator resolves who is asking before it draws, and every problem it then answers carries this header, whether the drawing failed, the read ran out of time or the store had no free connection. It does so on the plain read, with expand=items, with format=csv or png, and with revision. It is absent from a problem answered before that point or outside the read, which are 400 request_invalid, 401, 404 for a component the caller cannot read or a format it does not have, 410 component_withdrawn, a 429, a 503 raised before the read began, such as capacity_exhausted, and a 500 internal_error, and from every problem to any other reader. */
    ComponentProblemETag: string;
    Location: string;
    /** @description The request headers the response varies on, a comma-separated list that names Accept. The list can name others, such as Origin where the deployment's CORS layer adds it. */
    VaryAccept: string;
    /** @description The trace id of the request, the same as a problem's trace_id. Every origin response has it except one whose Cache-Control is public, which a shared cache can serve to many requests. */
    DfoTraceId: string;
    /** @description The W3C Server-Timing header, the timings of the request's phases as the service's request line records them. */
    ServerTiming: string;
    /** @description The version's cv_ id, by which the edge purges the facts when the version is withdrawn, replaced or expires. */
    VersionCacheTag: components["schemas"]["VersionId"];
    /** @description RFC 6750. Bearer realm="dfo" with error="invalid_token" for a credential that fails a check or is missing where one is needed, or error="insufficient_scope", scope="builds" (scope="components" on a component write) for a guest or a caller without a token over what it may do. */
    WwwAuthenticate: string;
    /** @description The media types the route takes, on a 415 of a POST. */
    AcceptPost: string;
    /** @description The media types the route takes, on a 415 of a PATCH. */
    AcceptPatch: string;
    /** @description RFC 9745. When the operation was deprecated, on every response of an operation the service document's deprecations lists. */
    Deprecation: string;
    /** @description RFC 8594. When the operation stops answering, on every response of an operation the service document's deprecations lists. */
    Sunset: string;
    RetryAfter: number;
    /** @description On every response of api to a request a limit counts, in the no-store class, for any caller and on any status, 304, 401 and 429 included. The caller's per-minute limit of the request's metered class, which for a version request is read-heavy, or on a 429 from a build limit or a daily limit the limit that refused it. An invalid credential reports the address bucket without charging it. A response the edge serves from its cache, and any response in the stored or short class, has none. Listed in Access-Control-Expose-Headers. */
    RateLimitLimit: number;
    /** @description What remains of the count that X-RateLimit-Limit names, on the same responses. It is the serving instance's advisory count, so another instance can answer with a different one. */
    RateLimitRemaining: number;
    /** @description Whole seconds to the end of the window of the count that X-RateLimit-Limit names, on the same responses. */
    RateLimitReset: number;
    PreferenceApplied: string;
    LinkNext: string;
  };
  pathItems: never;
}
export type $defs = Record<string, never>;
export interface operations {
  getService: {
    parameters: {
      query?: never;
      header?: {
        "If-None-Match"?: components["parameters"]["IfNoneMatch"];
      };
      path?: never;
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description The service document. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ETag"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["ServiceDocument"];
        };
      };
      304: components["responses"]["NotModified"];
      400: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  getOpenApi: {
    parameters: {
      query?: never;
      header?: {
        "If-None-Match"?: components["parameters"]["IfNoneMatch"];
      };
      path?: never;
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description This document. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ETag"];
          [name: string]: unknown;
        };
        content: {
          "application/json": Record<string, never>;
        };
      };
      304: components["responses"]["NotModified"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  resolveQuestion: {
    parameters: {
      query?: never;
      header?: {
        /** @description RFC 9110 content negotiation. text/event-stream preferred over application/json asks for the stream, and any other value, *\/* included, the buffered JSON body. */
        Accept?: components["parameters"]["AcceptAnswer"];
      };
      path?: never;
      cookie?: never;
    };
    requestBody: {
      content: {
        "application/json": components["schemas"]["AnswerRequest"];
      };
    };
    responses: {
      /** @description The answer, buffered or streamed. A declined question is a 200 with a refusal. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["CacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["Answer"];
          "text/event-stream": string;
        };
      };
      400: components["responses"]["Problem"];
      401: components["responses"]["ProblemUnauthenticated"];
      403: components["responses"]["Problem"];
      404: components["responses"]["Problem"];
      409: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      413: components["responses"]["Problem"];
      415: components["responses"]["ProblemUnsupportedMediaTypePost"];
      422: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  postDataset: {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    requestBody: {
      content: {
        "application/json": components["schemas"]["DatasetCreateRequest"];
      };
    };
    responses: {
      /** @description Already stored. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["CacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["Dataset"];
        };
      };
      /** @description Stored now. */
      201: {
        headers: {
          "Cache-Control": components["headers"]["CacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          Location: components["headers"]["Location"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["Dataset"];
        };
      };
      400: components["responses"]["Problem"];
      401: components["responses"]["ProblemUnauthenticated"];
      404: components["responses"]["Problem"];
      409: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      413: components["responses"]["Problem"];
      415: components["responses"]["ProblemUnsupportedMediaTypePost"];
      422: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  getDataset: {
    parameters: {
      query?: never;
      header?: {
        "If-None-Match"?: components["parameters"]["IfNoneMatch"];
      };
      path: {
        /** @description A version 2 spec_ id, or an old id that the id map has. Old ids have the same grammars. */
        id: components["schemas"]["DatasetOrOldId"];
      };
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description The dataset. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ETag"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["Dataset"];
        };
      };
      304: components["responses"]["NotModified"];
      /** @description An identity version 1 spec_ id or an ops_ id with a publishable mapping, to its identity version 2 dataset, for good. */
      308: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          Location: components["headers"]["Location"];
          [name: string]: unknown;
        };
        content?: never;
      };
      404: components["responses"]["Problem"];
      409: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  getDatasetOptions: {
    parameters: {
      query: {
        /** @description The axis to list. provider, recipient and place are the roles of the dataset and list the part's entity options, so provider lists the donors. Which streams of a donor's aid count, bilateral or multilateral, is the flow_scope axis of AlternativeScope. The three come with coverage, no parent, and the edit that picks each. source, unit and method list the facet options on provenance, unit and measurement method, each with the edit that picks it. currency lists the currencies the dataset's unit conversion converts to, each with the years and base years it converts and the edits that state it at current and at constant prices. base_year, with currency=, lists the base years a constant-price request in that currency converts at, each with the edit that states it. Any other value is the property id of one of the dataset's constraint slots, and its options carry rows, rows_exact, parent and the edit that binds the slot to the option's code (set.slots). A value the dataset does not take answers 400 request_invalid, and the detail lists the values it does. A derived dataset lists no options and answers 404 not_found. A stored definition the engine refuses answers 422 with the engine's code, as POST /v2/search/resolve does for the same base. provider, recipient and place answer it only for a unit no member can change, which is recipe_not_declared, facet_binding_unsupported, or a rate_coverage_gap whose tables lack a rate for the currency the unit names, and list their options otherwise, since another member can bring data; rate_coverage_gap states in detail and params what the conversion lacks, the base years that work at constant prices, and in detail the years that convert where a narrower window is the way on. A dataset with no data in its window lists its options. A dataset at either identity version, with or without party_totals, lists its options, and each edit names that dataset as its base. An identity version 1 dataset whose shape names a variable has no axis to choose on and answers 422 pinned_variable. */
        axis: string;
        /** @description Which places axis=place lists. peers lists the places of the same type as the one the dataset names, or every country where it names none. inside lists those one level inside it, such as the states of a country or the countries of a continent. With another axis, and inside on a dataset that names no place, several, or one of a type with no places inside it, it answers 400 request_invalid. A place whose inner places are not in the data lists none. */
        place_scope?: ("peers" | "inside") | (string & {});
        /** @description The ISO 4217 code of a currency axis=currency lists, whose base years axis=base_year lists. Required with axis=base_year and refused with any other axis, each 400 request_invalid, as is a currency the dataset does not convert to. */
        currency?: string;
        page_size?: components["parameters"]["PageSize"];
        page_token?: components["parameters"]["PageToken"];
      };
      header?: {
        "If-None-Match"?: components["parameters"]["IfNoneMatch"];
      };
      path: {
        /** @description An identity version 2 spec_ id, or an old id that the id map has, which answers 308 to the same path on its identity version 2 dataset on GET /v2/datasets/{id}, its options, a version request and the versions list. GET /v2/datasets/{id}/versions/{cv} and its data read the version first. Old ids have the same grammars. */
        id: components["parameters"]["DatasetPathId"];
      };
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description A page of options. */
      200: {
        headers: {
          /** @description The short class, or no-store on a page with partial true. */
          "Cache-Control":
            ("public, max-age=0, must-revalidate, s-maxage=60" | "no-store") | (string & {});
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ETag"];
          Link: components["headers"]["LinkNext"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["OptionPage"];
        };
      };
      304: components["responses"]["PageNotModified"];
      /** @description An identity version 1 spec_ id or an ops_ id with a publishable mapping, to the same path on its identity version 2 dataset, for good. 308 keeps the method and the body. */
      308: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          Location: components["headers"]["Location"];
          [name: string]: unknown;
        };
        content?: never;
      };
      400: components["responses"]["Problem"];
      401: components["responses"]["ProblemUnauthenticated"];
      404: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      422: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      502: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  listVersions: {
    parameters: {
      query?: {
        /** @description Versions built after this one. */
        since?: components["schemas"]["VersionId"];
        page_size?: components["parameters"]["PageSize"];
        page_token?: components["parameters"]["PageToken"];
      };
      header?: {
        "If-None-Match"?: components["parameters"]["IfNoneMatch"];
      };
      path: {
        /** @description An identity version 2 spec_ id, or an old id that the id map has, which answers 308 to the same path on its identity version 2 dataset on GET /v2/datasets/{id}, its options, a version request and the versions list. GET /v2/datasets/{id}/versions/{cv} and its data read the version first. Old ids have the same grammars. */
        id: components["parameters"]["DatasetPathId"];
      };
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description A page of versions. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ETag"];
          Link: components["headers"]["LinkNext"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["VersionPage"];
        };
      };
      304: components["responses"]["PageNotModified"];
      /** @description An identity version 1 spec_ id or an ops_ id with a publishable mapping, to the same path on its identity version 2 dataset, for good. 308 keeps the method and the body. */
      308: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          Location: components["headers"]["Location"];
          [name: string]: unknown;
        };
        content?: never;
      };
      400: components["responses"]["Problem"];
      404: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  requestVersion: {
    parameters: {
      query?: {
        /** @description With a format, 200 and 201 become 303 to the rows URL in that format. */
        format?: ("csv" | "parquet" | "xlsx" | "bundle") | (string & {});
      };
      header?: {
        /** @description RFC 7240 preferences. wait=N asks to wait up to N seconds, at most 60, and a larger N waits 60. The version request waits 25 s without it, and the job read returns at once. Preferences the route does not honour are ignored, and Preference-Applied names the ones it honoured. */
        Prefer?: components["parameters"]["PreferWait"];
      };
      path: {
        /** @description An identity version 2 spec_ id, or an old id that the id map has, which answers 308 to the same path on its identity version 2 dataset on GET /v2/datasets/{id}, its options, a version request and the versions list. GET /v2/datasets/{id}/versions/{cv} and its data read the version first. Old ids have the same grammars. */
        id: components["parameters"]["DatasetPathId"];
      };
      cookie?: never;
    };
    /** @description A plain version request sends the body {} with Content-Type application/json, so curl -H 'Content-Type application/json' -d '{}' works, and a form on another site is refused with 415 unsupported_media_type and Accept-Post application/json. rebuild and priority go in the body, and either in the query answers 400 request_invalid with parameter naming it. */
    requestBody: {
      content: {
        "application/json": components["schemas"]["VersionRequest"];
      };
    };
    responses: {
      /** @description A version is stored. Its facts. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["CacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          "Content-Location": components["headers"]["Location"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["VersionFacts"];
        };
      };
      /** @description None stored, or a rebuild, and built inside the wait. The facts of the version the build made. A rebuild whose data are unchanged returns the version it names, with the built_at it had. */
      201: {
        headers: {
          "Cache-Control": components["headers"]["CacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          Location: components["headers"]["Location"];
          "Preference-Applied": components["headers"]["PreferenceApplied"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["VersionFacts"];
        };
      };
      /** @description The build outlasts the wait, or the body asks for priority background, or the build this request joined outlasts the wait, or the caller has no room for another waiting request. The job. */
      202: {
        headers: {
          "Cache-Control": components["headers"]["CacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          Location: components["headers"]["Location"];
          "Retry-After": components["headers"]["RetryAfter"];
          "Preference-Applied": components["headers"]["PreferenceApplied"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["Job"];
        };
      };
      /** @description With format=, the 200 and 201 outcomes redirect to the rows URL. */
      303: {
        headers: {
          "Cache-Control": components["headers"]["CacheNoStore"];
          Location: components["headers"]["Location"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          "Preference-Applied": components["headers"]["PreferenceApplied"];
          [name: string]: unknown;
        };
        content?: never;
      };
      /** @description An identity version 1 spec_ id or an ops_ id with a publishable mapping, to the same path on its identity version 2 dataset, for good. 308 keeps the method and the body. */
      308: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          Location: components["headers"]["Location"];
          [name: string]: unknown;
        };
        content?: never;
      };
      400: components["responses"]["Problem"];
      401: components["responses"]["ProblemUnauthenticated"];
      403: components["responses"]["Problem"];
      404: components["responses"]["Problem"];
      409: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      413: components["responses"]["Problem"];
      415: components["responses"]["ProblemUnsupportedMediaTypePost"];
      422: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      502: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      504: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  getVersion: {
    parameters: {
      query?: {
        /** @description Pages series beyond 500, with the next_page_token of the facts. A token is bound to the version whose facts issued it, and any other token answers 400 request_invalid. */
        page_token?: string;
      };
      header?: {
        "If-None-Match"?: components["parameters"]["IfNoneMatch"];
      };
      path: {
        /** @description An identity version 2 spec_ id, or an old id that the id map has, which answers 308 to the same path on its identity version 2 dataset on GET /v2/datasets/{id}, its options, a version request and the versions list. GET /v2/datasets/{id}/versions/{cv} and its data read the version first. Old ids have the same grammars. */
        id: components["parameters"]["DatasetPathId"];
        /** @description A cv_ id, or an ocv_ id under an ops_ dataset id, which answers 308 to the dataset the ops_ id maps to. */
        cv: components["parameters"]["VersionIdPath"];
      };
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description The facts. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["VersionETag"];
          "Cache-Tag": components["headers"]["VersionCacheTag"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["VersionFacts"];
        };
      };
      304: components["responses"]["NotModified"];
      /** @description A version is read by its own row first, so a version stored under the path's dataset id is served there even when the id map has that dataset. Without one, a cv_ the id map has as a pinned version's answers 308 to its kept cv_ under that version's own dataset, with the rest of the path and the query kept, and an ocv_ under an ops_ id with a publishable mapping answers 308 to its identity version 2 dataset alone. Any other version of a dataset the id map has answers 404 not_found with next naming the identity version 2 dataset. */
      308: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          Location: components["headers"]["Location"];
          [name: string]: unknown;
        };
        content?: never;
      };
      400: components["responses"]["Problem"];
      404: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  getData: {
    parameters: {
      query?: {
        format?: ("parquet" | "csv" | "xlsx" | "bundle" | "json" | "frame") | (string & {});
        page_size?: components["parameters"]["PageSize"];
        page_token?: components["parameters"]["PageToken"];
      };
      header?: {
        "If-None-Match"?: components["parameters"]["IfNoneMatch"];
      };
      path: {
        /** @description An identity version 2 spec_ id, or an old id that the id map has, which answers 308 to the same path on its identity version 2 dataset on GET /v2/datasets/{id}, its options, a version request and the versions list. GET /v2/datasets/{id}/versions/{cv} and its data read the version first. Old ids have the same grammars. */
        id: components["parameters"]["DatasetPathId"];
        /** @description A cv_ id, or an ocv_ id under an ops_ dataset id, which answers 308 to the dataset the ops_ id maps to. */
        cv: components["parameters"]["VersionIdPath"];
      };
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description format=json, a page of rows, read from the version's Parquet file with its columns, values and names, so a page never changes. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ETag"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["RowPage"];
        };
      };
      /** @description A file, by a storage URL signed for 5 minutes. */
      302: {
        headers: {
          "Cache-Control": components["headers"]["CacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          Location: components["headers"]["Location"];
          [name: string]: unknown;
        };
        content?: never;
      };
      304: components["responses"]["NotModified"];
      /** @description A version is read by its own row first, so a version stored under the path's dataset id is served there even when the id map has that dataset. Without one, a cv_ the id map has as a pinned version's answers 308 to its kept cv_ under that version's own dataset, with the rest of the path and the query kept, and an ocv_ under an ops_ id with a publishable mapping answers 308 to its identity version 2 dataset alone. Any other version of a dataset the id map has answers 404 not_found with next naming the identity version 2 dataset. */
      308: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          Location: components["headers"]["Location"];
          [name: string]: unknown;
        };
        content?: never;
      };
      400: components["responses"]["Problem"];
      401: components["responses"]["ProblemUnauthenticated"];
      403: components["responses"]["Problem"];
      404: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      422: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  getJob: {
    parameters: {
      query?: never;
      header?: {
        /** @description RFC 7240 preferences. wait=N asks to wait up to N seconds, at most 60, and a larger N waits 60. The version request waits 25 s without it, and the job read returns at once. Preferences the route does not honour are ignored, and Preference-Applied names the ones it honoured. */
        Prefer?: components["parameters"]["PreferWait"];
      };
      path: {
        id: components["schemas"]["JobId"];
      };
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description The job. Returns at once without Prefer. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["CacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          "Preference-Applied": components["headers"]["PreferenceApplied"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["Job"];
        };
      };
      400: components["responses"]["Problem"];
      401: components["responses"]["ProblemUnauthenticated"];
      404: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  getNodes: {
    parameters: {
      query?: {
        id?: components["schemas"]["NodeId"][];
        name?: string[];
        kind?: components["schemas"]["NodeBrowseKind"];
        /** @description Only with kind=indicator. */
        format?: ("json" | "parquet") | (string & {});
        page_size?: components["parameters"]["PageSize"];
        page_token?: components["parameters"]["PageToken"];
      };
      header?: {
        "If-None-Match"?: components["parameters"]["IfNoneMatch"];
      };
      path?: never;
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description One of three shapes, by mode. */
      200: {
        headers: {
          /** @description The short class, or no-store when built from a cut read. */
          "Cache-Control":
            ("public, max-age=0, must-revalidate, s-maxage=60" | "no-store") | (string & {});
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ETag"];
          [name: string]: unknown;
        };
        content: {
          "application/json":
            | components["schemas"]["NodeBatch"]
            | components["schemas"]["NameLookup"]
            | components["schemas"]["NodePage"];
        };
      };
      /** @description The complete indicator table as Parquet. The signed destination expires after five minutes. */
      302: {
        headers: {
          "Cache-Control": components["headers"]["CacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          Location: components["headers"]["Location"];
          [name: string]: unknown;
        };
        content?: never;
      };
      304: components["responses"]["NotModified"];
      400: components["responses"]["Problem"];
      404: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      502: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      504: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  getNodeDetail: {
    parameters: {
      query: {
        id: components["schemas"]["NodeId"];
        /** @description For indicators. The place whose observed years the coverage read returns. */
        place?: components["schemas"]["NodeId"];
      };
      header?: {
        "If-None-Match"?: components["parameters"]["IfNoneMatch"];
      };
      path?: never;
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description The node. Any view= answers 400 request_invalid naming the parameter. */
      200: {
        headers: {
          /** @description The short class, or no-store when built from a cut read. */
          "Cache-Control":
            ("public, max-age=0, must-revalidate, s-maxage=60" | "no-store") | (string & {});
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ETag"];
          [name: string]: unknown;
        };
        content: {
          /**
           * @example {
           *       "id": "country/KEN",
           *       "kind": "place",
           *       "place_type": "country",
           *       "label": "Kenya",
           *       "origin": "base"
           *     }
           */
          "application/json": components["schemas"]["NodeDetail"];
        };
      };
      304: components["responses"]["NotModified"];
      400: components["responses"]["Problem"];
      404: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      502: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      504: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  getNodeMembers: {
    parameters: {
      query: {
        id: components["schemas"]["NodeId"];
        relation: ("includes" | "child" | "code" | "variable" | "dataset") | (string & {});
        /** @description With relation=includes only. Membership on this date. A node whose authority records no membership dates refuses it with 400 request_invalid, parameter as_of. It is in the URL, so the edge cache keys on it. */
        as_of?: string;
        /** @description With relation=includes only. Another relation refuses it with 400 request_invalid, parameter projection. `places` is the countries, other_states and territories together, the places a figure over the group or region counts. A published total, such as DACMiddleEast, lists the members of the group it is for. */
        projection?:
          | (
              | "places"
              | "countries"
              | "other_states"
              | "territories"
              | "former_states"
              | "institutions"
            )
          | (string & {});
        page_size?: components["parameters"]["PageSize"];
        page_token?: components["parameters"]["PageToken"];
      };
      header?: {
        "If-None-Match"?: components["parameters"]["IfNoneMatch"];
      };
      path?: never;
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description A page of members. */
      200: {
        headers: {
          /** @description The short class, or no-store when built from a cut read. */
          "Cache-Control":
            ("public, max-age=0, must-revalidate, s-maxage=60" | "no-store") | (string & {});
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ETag"];
          [name: string]: unknown;
        };
        content: {
          /**
           * @example {
           *       "items": [
           *         {
           *           "id": "country/KEN",
           *           "label": "Kenya"
           *         }
           *       ],
           *       "count": 54
           *     }
           */
          "application/json": components["schemas"]["MemberPage"];
        };
      };
      304: components["responses"]["NotModified"];
      400: components["responses"]["Problem"];
      404: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      502: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      504: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  listComponents: {
    parameters: {
      query?: {
        owner?: "me" | (string & {});
        listed?: boolean;
        page_size?: components["parameters"]["PageSize"];
        page_token?: components["parameters"]["PageToken"];
      };
      header?: {
        "If-None-Match"?: components["parameters"]["IfNoneMatch"];
      };
      path?: never;
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description A page of components. */
      200: {
        headers: {
          /** @description no-store for owner=me, short for listed=true */
          "Cache-Control": string;
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ETag"];
          Link: components["headers"]["LinkNext"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["ComponentPage"];
        };
      };
      304: components["responses"]["PageNotModified"];
      400: components["responses"]["Problem"];
      401: components["responses"]["ProblemUnauthenticated"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  createComponent: {
    parameters: {
      query?: never;
      header: {
        /** @description A random value the caller makes to identify one create. Send a new one for each create, unique and hard to guess, such as a version 4 UUID, and repeat it when retrying that create. It is scoped to the caller, which is the component's owner, or the address of a caller without a token. It lasts 24 hours, or until its create settles when that is later. Signing in changes the caller, so a key sent before a sign-in is new after it, and repeating it under the account token makes a second component. To retry across a sign-in, repeat the create with the guest token and the same key. 200 or 201 returns the component. 410 subject_inactive means the guest's components are moving to the account. Then read GET /v2/components?owner=me with the account token, and send the create again only once the move has finished and the component is not there. A missing or malformed key, or more than one, answers 400 request_invalid. */
        "Idempotency-Key": components["parameters"]["IdempotencyKey"];
      };
      path?: never;
      cookie?: never;
    };
    requestBody: {
      content: {
        "application/json": components["schemas"]["ComponentCreateRequest"];
      };
    };
    responses: {
      /** @description The same caller sent this Idempotency-Key with the same body before, and the key is still bound to that create. The response is the component that request made, as it is stored now. Two creates with different keys make two components, whatever their bodies. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["ComponentCacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          Location: components["headers"]["Location"];
          ETag: components["headers"]["ComponentETag"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["ComponentStored"];
        };
      };
      /** @description Created. The component as stored, in the form of ComponentStored. */
      201: {
        headers: {
          "Cache-Control": components["headers"]["ComponentCacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          Location: components["headers"]["Location"];
          ETag: components["headers"]["ComponentETag"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["ComponentStored"];
        };
      };
      400: components["responses"]["Problem"];
      401: components["responses"]["ProblemUnauthenticated"];
      403: components["responses"]["Problem"];
      404: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      413: components["responses"]["Problem"];
      415: components["responses"]["ProblemUnsupportedMediaTypePost"];
      422: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  getComponent: {
    parameters: {
      query?: {
        /** @description The JSON response for an older revision includes its editing state and revisions entry and omits payload and drawn_on. CSV and PNG for an older revision use its recorded frame and selection. If the recorded version has expired, the response is 410 version_expired. */
        revision?: number;
        /** @description With expand=items a page has its items drawn in place, as an anonymous caller can read them. An item that cannot be shown stays an id, and problems says why, by the code that the item answers when it is read by itself. An unpublished item is given as one that does not exist. Each item is held to 2 MiB, as a component read by itself is, and the items together to 8 MiB. One that does not fit has the problem select_limit_exceeded, and the items after it are drawn while they fit. A page answers 200 whatever the problems of its items. A store that does not answer is no problem of an item, and the page then answers 503 service_unavailable. The bound of an item leaves out its description, and the stat_var_label, unit_label, measurementMethod_label and provenance_label of its rows, as the bound of one component does in JSON or CSV, so a body can exceed 2 MiB by those members. */
        expand?: "items" | (string & {});
        /** @description json by default. png is the image of a published component. A page has none, and answers 404 not_found. csv returns exactly the rows drawn for that revision in display order. expand=items requires json. */
        format?: ("json" | "png" | "csv") | (string & {});
      };
      header?: {
        "If-None-Match"?: components["parameters"]["IfNoneMatch"];
      };
      path: {
        id: components["parameters"]["ComponentIdPath"];
      };
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description The component, with format=png its image, with format=csv its shown rows. An older revision has its editing state and no payload. Every JSON read has an ETag, an owner's read of an unpublished component included. Any view= answers 400 request_invalid naming the parameter. */
      200: {
        headers: {
          /** @description The file name of the CSV. */
          "Content-Disposition"?: string;
          "Cache-Control": components["headers"]["ComponentReadCache"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ComponentETag"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["Component"];
          /** @description payload.rows as CSV (format=csv). */
          "text/csv": string;
          /** @description The image of a published component, in the cache class of the selected component read. */
          "image/png": string;
        };
      };
      304: components["responses"]["ComponentNotModified"];
      /** @description A current old alias redirects to its canonical component and maps any requested legacy revision. */
      308: {
        headers: {
          "Cache-Control": components["headers"]["CacheNoStore"];
          Location: components["headers"]["Location"];
          [name: string]: unknown;
        };
        content?: never;
      };
      400: components["responses"]["Problem"];
      401: components["responses"]["ProblemUnauthenticated"];
      404: components["responses"]["ComponentReadProblem"];
      410: components["responses"]["ComponentReadProblem"];
      422: components["responses"]["ComponentReadProblem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ComponentReadRetry"];
      default: components["responses"]["Problem"];
    };
  };
  withdrawComponent: {
    parameters: {
      query?: never;
      header?: {
        /** @description One strong tag from a response to a caller who may write the component, its owner or a curator of a public one. It is a read's ETag or a withdrawal validator. A write compares only its stored-state part with the stored component, so a change in labels or drawing alone never refuses a write, and no write draws the component to compare. A tag with no stored-state part, such as the ETag any other reader gets, a stale one, a weak tag, a list or *, answers 412 edit_conflict with the current withdrawal validator in ETag and current. A request identical to one already stored is answered before its tag is compared, as the PATCH, DELETE and fix of a component state. A PATCH, fix or DELETE without If-Match answers 428 precondition_required. When the drawn version has itself expired or been withdrawn, three writes still go through. They are DELETE, a patch that replaces source, and a patch that leaves source, select and items alone and leaves the component unpublished, whether it unpublishes it or it was unpublished already, such as a new title. */
        "If-Match"?: components["parameters"]["IfMatch"];
      };
      path: {
        id: components["parameters"]["ComponentIdPath"];
      };
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description Withdrawn. The component as stored, in the form of ComponentStored. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["ComponentCacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ComponentETag"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["ComponentStored"];
        };
      };
      400: components["responses"]["Problem"];
      401: components["responses"]["ProblemUnauthenticated"];
      403: components["responses"]["Problem"];
      404: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      412: components["responses"]["ComponentEditConflict"];
      428: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  reviseComponent: {
    parameters: {
      query?: never;
      header?: {
        /** @description One strong tag from a response to a caller who may write the component, its owner or a curator of a public one. It is a read's ETag or a withdrawal validator. A write compares only its stored-state part with the stored component, so a change in labels or drawing alone never refuses a write, and no write draws the component to compare. A tag with no stored-state part, such as the ETag any other reader gets, a stale one, a weak tag, a list or *, answers 412 edit_conflict with the current withdrawal validator in ETag and current. A request identical to one already stored is answered before its tag is compared, as the PATCH, DELETE and fix of a component state. A PATCH, fix or DELETE without If-Match answers 428 precondition_required. When the drawn version has itself expired or been withdrawn, three writes still go through. They are DELETE, a patch that replaces source, and a patch that leaves source, select and items alone and leaves the component unpublished, whether it unpublishes it or it was unpublished already, such as a new title. */
        "If-Match"?: components["parameters"]["IfMatch"];
      };
      path: {
        id: components["parameters"]["ComponentIdPath"];
      };
      cookie?: never;
    };
    requestBody: {
      content: {
        "application/merge-patch+json": components["schemas"]["ComponentPatch"];
      };
    };
    responses: {
      /** @description The component as this patch stored it, in the form of ComponentStored, with the ETag the next write sends as If-Match. A published result, or a new source or selection, that cannot be drawn answers 410 version_expired, version_withdrawn or version_replaced, 404 dataset_unknown or version_unknown, 422 binding_invalid or select_limit_exceeded, or 503, writes no revision, and carries no validator. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["ComponentCacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ComponentETag"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["ComponentStored"];
        };
      };
      400: components["responses"]["Problem"];
      401: components["responses"]["ProblemUnauthenticated"];
      403: components["responses"]["Problem"];
      404: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      412: components["responses"]["ComponentEditConflict"];
      413: components["responses"]["Problem"];
      415: components["responses"]["ProblemUnsupportedMediaTypePatch"];
      422: components["responses"]["Problem"];
      428: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  fixComponent: {
    parameters: {
      query?: never;
      header?: {
        /** @description One strong tag from a response to a caller who may write the component, its owner or a curator of a public one. It is a read's ETag or a withdrawal validator. A write compares only its stored-state part with the stored component, so a change in labels or drawing alone never refuses a write, and no write draws the component to compare. A tag with no stored-state part, such as the ETag any other reader gets, a stale one, a weak tag, a list or *, answers 412 edit_conflict with the current withdrawal validator in ETag and current. A request identical to one already stored is answered before its tag is compared, as the PATCH, DELETE and fix of a component state. A PATCH, fix or DELETE without If-Match answers 428 precondition_required. When the drawn version has itself expired or been withdrawn, three writes still go through. They are DELETE, a patch that replaces source, and a patch that leaves source, select and items alone and leaves the component unpublished, whether it unpublishes it or it was unpublished already, such as a new title. */
        "If-Match"?: components["parameters"]["IfMatch"];
      };
      path: {
        id: components["parameters"]["ComponentIdPath"];
      };
      cookie?: never;
    };
    requestBody: {
      content: {
        "application/json": components["schemas"]["ComponentFixRequest"];
      };
    };
    responses: {
      /** @description The fixed component as stored, in the form of ComponentStored, with the ETag the next write sends as If-Match. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["ComponentCacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          ETag: components["headers"]["ComponentETag"];
          "X-RateLimit-Limit": components["headers"]["RateLimitLimit"];
          "X-RateLimit-Remaining": components["headers"]["RateLimitRemaining"];
          "X-RateLimit-Reset": components["headers"]["RateLimitReset"];
          [name: string]: unknown;
        };
        content: {
          "application/json": components["schemas"]["ComponentStored"];
        };
      };
      400: components["responses"]["Problem"];
      401: components["responses"]["ProblemUnauthenticated"];
      403: components["responses"]["Problem"];
      404: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      412: components["responses"]["ComponentEditConflict"];
      413: components["responses"]["Problem"];
      415: components["responses"]["ProblemUnsupportedMediaTypePost"];
      422: components["responses"]["Problem"];
      428: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  mcp: {
    parameters: {
      query?: never;
      header?: never;
      path?: never;
      cookie?: never;
    };
    requestBody: {
      content: {
        "application/json": components["schemas"]["McpRequest"];
      };
    };
    responses: {
      /** @description JSON-RPC response, or an SSE stream for that one request. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["CacheNoStore"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          [name: string]: unknown;
        };
        content: {
          "application/json": Record<string, never>;
          "text/event-stream": string;
        };
      };
      400: components["responses"]["Problem"];
      403: components["responses"]["Problem"];
      413: components["responses"]["Problem"];
      415: components["responses"]["ProblemUnsupportedMediaTypePost"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  getCitation: {
    parameters: {
      query?: never;
      header?: never;
      path: {
        /** @description A cv_ id, or an ocv_ id under an ops_ dataset id, which answers 308 to the dataset the ops_ id maps to. */
        cv: components["parameters"]["VersionIdPath"];
      };
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description The landing page. */
      200: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          Vary: components["headers"]["VaryAccept"];
          [name: string]: unknown;
        };
        content: {
          "text/html": string;
        };
      };
      /** @description To the version's facts. */
      303: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          Location: components["headers"]["Location"];
          Vary: components["headers"]["VaryAccept"];
          [name: string]: unknown;
        };
        content?: never;
      };
      404: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
  getCitationData: {
    parameters: {
      query?: {
        format?: ("parquet" | "csv" | "xlsx" | "bundle" | "json" | "frame") | (string & {});
      };
      header?: never;
      path: {
        /** @description A cv_ id, or an ocv_ id under an ops_ dataset id, which answers 308 to the dataset the ops_ id maps to. */
        cv: components["parameters"]["VersionIdPath"];
      };
      cookie?: never;
    };
    requestBody?: never;
    responses: {
      /** @description To the version's data link. */
      303: {
        headers: {
          "Cache-Control": components["headers"]["CacheShort"];
          "x-dfo-commit": components["headers"]["DfoCommit"];
          "x-dfo-trace-id": components["headers"]["DfoTraceId"];
          "Server-Timing": components["headers"]["ServerTiming"];
          Location: components["headers"]["Location"];
          Vary: components["headers"]["VaryAccept"];
          [name: string]: unknown;
        };
        content?: never;
      };
      400: components["responses"]["Problem"];
      404: components["responses"]["Problem"];
      410: components["responses"]["Problem"];
      429: components["responses"]["ProblemRetry"];
      500: components["responses"]["ProblemRetry"];
      503: components["responses"]["ProblemRetry"];
      default: components["responses"]["Problem"];
    };
  };
}
type WithRequired<T, K extends keyof T> = T & {
  [P in K]-?: T[P];
};

export type SpecId = components["schemas"]["SpecId"];
export type VersionId = components["schemas"]["VersionId"];
export type DatasetOrOldId = components["schemas"]["DatasetOrOldId"];
export type Ulid = components["schemas"]["Ulid"];
export type JobId = components["schemas"]["JobId"];
export type ComponentId = components["schemas"]["ComponentId"];
export type ReleaseId = components["schemas"]["ReleaseId"];
export type NodeId = components["schemas"]["NodeId"];
export type Action = components["schemas"]["Action"];
export type Problem = components["schemas"]["Problem"];
export type ProblemParams = components["schemas"]["ProblemParams"];
export type NextRequest = components["schemas"]["NextRequest"];
export type Answer = components["schemas"]["Answer"];
export type Part = components["schemas"]["Part"];
export type PartDefinite = components["schemas"]["PartDefinite"];
export type PartCandidates = components["schemas"]["PartCandidates"];
export type PartNoData = components["schemas"]["PartNoData"];
export type PartUnsupported = components["schemas"]["PartUnsupported"];
export type Route = components["schemas"]["Route"];
export type OpenAxis = components["schemas"]["OpenAxis"];
export type EntityAxis = components["schemas"]["EntityAxis"];
export type OpenAxisValue = components["schemas"]["OpenAxisValue"];
export type Licence = components["schemas"]["Licence"];
export type DatasetRef = components["schemas"]["DatasetRef"];
export type Token = components["schemas"]["Token"];
export type Name = components["schemas"]["Name"];
export type Assumption = components["schemas"]["Assumption"];
export type Departure = components["schemas"]["Departure"];
export type ScopeOptionRef = components["schemas"]["ScopeOptionRef"];
export type AnswerStep = components["schemas"]["AnswerStep"];
export type Members = components["schemas"]["Members"];
export type LabelledNode = components["schemas"]["LabelledNode"];
export type PlaceWithYears = components["schemas"]["PlaceWithYears"];
export type Coverage = components["schemas"]["Coverage"];
export type Candidate = components["schemas"]["Candidate"];
export type PartPreview = components["schemas"]["PartPreview"];
export type Refusal = components["schemas"]["Refusal"];
export type Warning = components["schemas"]["Warning"];
export type Alternative = components["schemas"]["Alternative"];
export type AlternativeMeasure = components["schemas"]["AlternativeMeasure"];
export type AlternativeRelated = components["schemas"]["AlternativeRelated"];
export type AlternativeNearest = components["schemas"]["AlternativeNearest"];
export type AlternativeAlternate = components["schemas"]["AlternativeAlternate"];
export type AlternativeScope = components["schemas"]["AlternativeScope"];
export type AlternativeEdit = components["schemas"]["AlternativeEdit"];
export type AlternativeList = components["schemas"]["AlternativeList"];
export type Edit = components["schemas"]["Edit"];
export type EditWhole = components["schemas"]["EditWhole"];
export type DatasetWhole = components["schemas"]["DatasetWhole"];
export type LabelledOption = components["schemas"]["LabelledOption"];
export type EditClear = components["schemas"]["EditClear"];
export type AnswerRequest = components["schemas"]["AnswerRequest"];
export type AnswerContext = components["schemas"]["AnswerContext"];
export type CarriedEntry = components["schemas"]["CarriedEntry"];
export type AnswerPartRequest = components["schemas"]["AnswerPartRequest"];
export type RouteRequest = components["schemas"]["RouteRequest"];
export type SkipCacheRequest = components["schemas"]["SkipCacheRequest"];
export type SseAccepted = components["schemas"]["SseAccepted"];
export type SseInterpretation = components["schemas"]["SseInterpretation"];
export type Dataset = components["schemas"]["Dataset"];
export type DatasetAsInput = components["schemas"]["DatasetAsInput"];
export type DataBuiltAt = components["schemas"]["DataBuiltAt"];
export type VersionRef = components["schemas"]["VersionRef"];
export type Retention = components["schemas"]["Retention"];
export type RetentionExpiresAt = components["schemas"]["RetentionExpiresAt"];
export type RetentionRule = components["schemas"]["RetentionRule"];
export type DefinitionBase = components["schemas"]["DefinitionBase"];
export type DefinitionBaseRoleName = components["schemas"]["DefinitionBase_roleName"];
export type DefinitionBaseRole = components["schemas"]["DefinitionBase_role"];
export type DefinitionBaseNode = components["schemas"]["DefinitionBase_node"];
export type DefinitionBaseNodes = components["schemas"]["DefinitionBase_nodes"];
export type DefinitionBaseBinding = components["schemas"]["DefinitionBase_binding"];
export type StoredDerivedV2 = components["schemas"]["StoredDerivedV2"];
export type StoredDerivedV2Aggregate = components["schemas"]["StoredDerivedV2_Aggregate"];
export type StoredDerivedV2CodeSelection = components["schemas"]["StoredDerivedV2_CodeSelection"];
export type StoredDerivedV2Compare = components["schemas"]["StoredDerivedV2_Compare"];
export type StoredDerivedV2Comparison = components["schemas"]["StoredDerivedV2_Comparison"];
export type StoredDerivedV2Filter = components["schemas"]["StoredDerivedV2_Filter"];
export type StoredDerivedV2FixedInput = components["schemas"]["StoredDerivedV2_FixedInput"];
export type StoredDerivedV2Growth = components["schemas"]["StoredDerivedV2_Growth"];
export type StoredDerivedV2Interval = components["schemas"]["StoredDerivedV2_Interval"];
export type StoredDerivedV2Join = components["schemas"]["StoredDerivedV2_Join"];
export type StoredDerivedV2Last = components["schemas"]["StoredDerivedV2_Last"];
export type StoredDerivedV2Latest = components["schemas"]["StoredDerivedV2_Latest"];
export type StoredDerivedV2LeftOut = components["schemas"]["StoredDerivedV2_LeftOut"];
export type StoredDerivedV2Level = components["schemas"]["StoredDerivedV2_Level"];
export type StoredDerivedV2PlaceLevelSelection =
  components["schemas"]["StoredDerivedV2_PlaceLevelSelection"];
export type StoredDerivedV2Rank = components["schemas"]["StoredDerivedV2_Rank"];
export type StoredDerivedV2Share = components["schemas"]["StoredDerivedV2_Share"];
export type StoredDerivedV2Span = components["schemas"]["StoredDerivedV2_Span"];
export type StoredDefinitionV2 = components["schemas"]["StoredDefinitionV2"];
export type ChartIntentLine = components["schemas"]["ChartIntentLine"];
export type ChartIntentBar = components["schemas"]["ChartIntentBar"];
export type ChartIntentTable = components["schemas"]["ChartIntentTable"];
export type ChartIntentKeyNumber = components["schemas"]["ChartIntentKeyNumber"];
export type ChartIntentWindow = components["schemas"]["ChartIntentWindow"];
export type ChartIntentRelativePeriod = components["schemas"]["ChartIntentRelativePeriod"];
export type DefinitionSet = components["schemas"]["DefinitionSet"];
export type DefinitionDerived = components["schemas"]["DefinitionDerived"];
export type DatasetCreateRequest = components["schemas"]["DatasetCreateRequest"];
export type OptionItem = components["schemas"]["OptionItem"];
export type OptionCoverage = components["schemas"]["OptionCoverage"];
export type OptionEntity = components["schemas"]["OptionEntity"];
export type OptionEdits = components["schemas"]["OptionEdits"];
export type OptionFacet = components["schemas"]["OptionFacet"];
export type OptionSlot = components["schemas"]["OptionSlot"];
export type OptionCurrency = components["schemas"]["OptionCurrency"];
export type OptionBaseYear = components["schemas"]["OptionBaseYear"];
export type ConversionPrices = components["schemas"]["ConversionPrices"];
export type VersionFacts = components["schemas"]["VersionFacts"];
export type VersionFactsBase = components["schemas"]["VersionFactsBase"];
export type OneYearMembers = components["schemas"]["OneYearMembers"];
export type OneYearGroup = components["schemas"]["OneYearGroup"];
export type OneYearFigures = components["schemas"]["OneYearFigures"];
export type Series = components["schemas"]["Series"];
export type SeriesPoint = components["schemas"]["SeriesPoint"];
export type Citation = components["schemas"]["Citation"];
export type Files = components["schemas"]["Files"];
export type FileDigest = components["schemas"]["FileDigest"];
export type FileLink = components["schemas"]["FileLink"];
export type FileState = components["schemas"]["FileState"];
export type FileReadyIn = components["schemas"]["FileReadyIn"];
export type Job = components["schemas"]["Job"];
export type JobQueued = components["schemas"]["JobQueued"];
export type JobRunning = components["schemas"]["JobRunning"];
export type JobSucceeded = components["schemas"]["JobSucceeded"];
export type JobFailed = components["schemas"]["JobFailed"];
export type JobOther = components["schemas"]["JobOther"];
export type JobResult = components["schemas"]["JobResult"];
export type VersionRequest = components["schemas"]["VersionRequest"];
export type NodeKind = components["schemas"]["NodeKind"];
export type NodeBrowseKind = components["schemas"]["NodeBrowseKind"];
export type PlaceType = components["schemas"]["PlaceType"];
export type NodeOrigin = components["schemas"]["NodeOrigin"];
export type PublisherDataset = components["schemas"]["PublisherDataset"];
export type Node = components["schemas"]["Node"];
export type NodeDetail = components["schemas"]["NodeDetail"];
export type NodeBatch = components["schemas"]["NodeBatch"];
export type NameLookup = components["schemas"]["NameLookup"];
export type NodePage = components["schemas"]["NodePage"];
export type ComponentKind = components["schemas"]["ComponentKind"];
export type ComponentView = components["schemas"]["ComponentView"];
export type ComponentLayoutPlace = components["schemas"]["ComponentLayoutPlace"];
export type ComponentLayoutCardRequest = components["schemas"]["ComponentLayoutCardRequest"];
export type ComponentLayoutCard = components["schemas"]["ComponentLayoutCard"];
export type ComponentSourceRequest = components["schemas"]["ComponentSourceRequest"];
export type ComponentSource = components["schemas"]["ComponentSource"];
export type ComponentSelect = components["schemas"]["ComponentSelect"];
export type ComponentBase = components["schemas"]["ComponentBase"];
export type ComponentDrawnOn = components["schemas"]["ComponentDrawnOn"];
export type ComponentStored = components["schemas"]["ComponentStored"];
export type Component = components["schemas"]["Component"];
export type Description = components["schemas"]["Description"];
export type DescriptionAtMint = components["schemas"]["DescriptionAtMint"];
export type DescriptionSourceCodes = components["schemas"]["DescriptionSourceCodes"];
export type DescriptionRef = components["schemas"]["DescriptionRef"];
export type DescriptionSpan = components["schemas"]["DescriptionSpan"];
export type DescriptionUnit = components["schemas"]["DescriptionUnit"];
export type DescriptionUnitSide = components["schemas"]["DescriptionUnitSide"];
export type DescriptionInput = components["schemas"]["DescriptionInput"];
export type DescriptionStep = components["schemas"]["DescriptionStep"];
export type DescriptionStepInput = components["schemas"]["DescriptionStepInput"];
export type ComponentTitle = components["schemas"]["ComponentTitle"];
export type ComponentText = components["schemas"]["ComponentText"];
export type ComponentRequestBase = components["schemas"]["ComponentRequestBase"];
export type ComponentShownRequest = components["schemas"]["ComponentShownRequest"];
export type ComponentItemRequest = components["schemas"]["ComponentItemRequest"];
export type ComponentFixRequest = components["schemas"]["ComponentFixRequest"];
export type ComponentCreateRequest = components["schemas"]["ComponentCreateRequest"];
export type ComponentPatch = components["schemas"]["ComponentPatch"];
export type OptionPage = components["schemas"]["OptionPage"];
export type VersionPage = components["schemas"]["VersionPage"];
export type RowPage = components["schemas"]["RowPage"];
export type PreviewRow = components["schemas"]["PreviewRow"];
export type FrameRow = components["schemas"]["FrameRow"];
export type MemberPage = components["schemas"]["MemberPage"];
export type ComponentPage = components["schemas"]["ComponentPage"];
export type ServiceDocument = components["schemas"]["ServiceDocument"];
export type ItemProblem = components["schemas"]["ItemProblem"];
export type McpRequest = components["schemas"]["McpRequest"];
export type McpGetDataResult = components["schemas"]["McpGetDataResult"];
export type McpAnswer = components["schemas"]["McpAnswer"];
export type McpPart = components["schemas"]["McpPart"];
export type McpReducedPart = components["schemas"]["McpReducedPart"];
export type McpFacts = components["schemas"]["McpFacts"];
export type ComponentBaseExtensible = components["schemas"]["ComponentBaseExtensible"];
export type ComponentDrawnOnExtensible = components["schemas"]["ComponentDrawnOnExtensible"];
export type PartExtensible = components["schemas"]["PartExtensible"];
export type ProblemParamsExtensible = components["schemas"]["ProblemParamsExtensible"];
export type RetentionRuleExtensible = components["schemas"]["RetentionRuleExtensible"];
export type VersionFactsBaseExtensible = components["schemas"]["VersionFactsBaseExtensible"];
