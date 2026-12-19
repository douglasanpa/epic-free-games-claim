export type MessageRequest = {
    target: string;
    action: string;
    data?: any;
}

// The Docker build's one question, from the popup to the background (see
// entrypoints/utils/dockerBackgroundCheck.ts): which build of the image the
// code running as the background is. The store build's background does not
// know the action, and answers nothing.
export const DOCKER_BUILD_ACTION = "dockerBuild";

// Its answer: the number the image's build stage wrote into the manifest's
// version (see dockerNotify.ts's dockerBuild).
export type DockerBuildAnswer = {
    build: string;
};
